"""
JARVIS mobile dashboard.

A tiny FastAPI server that exposes JARVIS data over HTTP so the señor can see
his calendar / plan / news on his phone via Tailscale (or any private network).

Endpoints
---------
GET /                       → mobile-friendly HTML dashboard (requires ?token=)
GET /api/state              → {jarvis: 'online', time: '…'}
GET /api/calendar/today     → today's events
GET /api/plan               → plan_progress 'full' output
GET /api/news               → news_headlines output
GET /api/all                → merged payload for the dashboard polling loop

Auth
----
A single token is generated on first launch and stored at
`config/dashboard_token.json`. Any request must pass `?token=<value>` or the
`X-Dashboard-Token` header. Without it → 401.

Lifecycle
---------
`start_dashboard_in_background()` spins up uvicorn in a daemon thread so the
main JARVIS event loop is not blocked.
"""

from __future__ import annotations

import json
import logging
import secrets
import threading
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse

# These imports reuse JARVIS's existing tools — same code, same data.
from actions.calendar_tool  import calendar_query
from actions.plan_progress  import plan_progress
from actions.news_headlines import news_headlines

# ByteNova 90-day plan portal data layer.
from web import portal_store

logger = logging.getLogger("jarvis.dashboard")

BASE_DIR     = Path(__file__).resolve().parent.parent
TOKEN_PATH   = BASE_DIR / "config" / "dashboard_token.json"
DEFAULT_HOST = "0.0.0.0"   # bind on all interfaces so phone over LAN/Tailscale can reach it
DEFAULT_PORT = 8765


# ---------------------------------------------------------------------------
# Token bootstrap
# ---------------------------------------------------------------------------
def _get_or_create_token() -> str:
    if TOKEN_PATH.exists():
        try:
            data = json.loads(TOKEN_PATH.read_text(encoding="utf-8"))
            tok = data.get("token")
            if isinstance(tok, str) and len(tok) >= 16:
                return tok
        except Exception:
            pass
    new = secrets.token_urlsafe(24)
    TOKEN_PATH.write_text(json.dumps({"token": new}, ensure_ascii=False), encoding="utf-8")
    logger.info("Dashboard token generated at %s", TOKEN_PATH)
    return new


TOKEN = _get_or_create_token()


# ---------------------------------------------------------------------------
# FastAPI app
# ---------------------------------------------------------------------------
app = FastAPI(title="JARVIS Dashboard", docs_url=None, redoc_url=None, openapi_url=None)


def _check_token(request: Request) -> None:
    qp = request.query_params.get("token")
    hdr = request.headers.get("X-Dashboard-Token")
    if qp != TOKEN and hdr != TOKEN:
        raise HTTPException(status_code=401, detail="invalid or missing token")


@app.get("/api/state")
async def api_state(request: Request) -> dict[str, Any]:
    _check_token(request)
    from datetime import datetime
    return {
        "jarvis":  "online",
        "time":    datetime.now().strftime("%H:%M"),
        "date":    datetime.now().strftime("%A %d %B %Y"),
    }


@app.get("/api/calendar/today")
async def api_calendar_today(request: Request) -> dict[str, Any]:
    _check_token(request)
    text = calendar_query({"scope": "today"})
    return {"text": text}


@app.get("/api/plan")
async def api_plan(request: Request) -> dict[str, Any]:
    _check_token(request)
    return {"text": plan_progress({"mode": "full"})}


@app.get("/api/news")
async def api_news(request: Request) -> dict[str, Any]:
    _check_token(request)
    return {"text": news_headlines({"world_count": 5, "colombia_count": 3})}


@app.get("/api/all")
async def api_all(request: Request) -> dict[str, Any]:
    """Merged payload — minimizes round-trips on slow mobile connections."""
    _check_token(request)
    from datetime import datetime
    payload: dict[str, Any] = {
        "jarvis": "online",
        "time":   datetime.now().strftime("%H:%M"),
        "date":   datetime.now().strftime("%A %d %B %Y"),
    }
    # Each fetch is wrapped — one slow source shouldn't tank the whole dashboard.
    try:
        payload["calendar"] = calendar_query({"scope": "today"})
    except Exception as e:
        payload["calendar"] = f"Error: {e!r}"
    try:
        payload["plan"] = plan_progress({"mode": "full"})
    except Exception as e:
        payload["plan"] = f"Error: {e!r}"
    try:
        payload["news"] = news_headlines({"world_count": 5, "colombia_count": 3})
    except Exception as e:
        payload["news"] = f"Error: {e!r}"
    return payload


# ---------------------------------------------------------------------------
# HTML dashboard (single page, mobile-first, dark theme)
# ---------------------------------------------------------------------------
_DASHBOARD_HTML = """<!doctype html>
<html lang="es">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#0b1020">
<title>JARVIS · Dashboard</title>
<style>
  :root {
    --bg:        #0b1020;
    --panel:     #121835;
    --panel-2:   #0f1430;
    --text:      #e6ecff;
    --text-dim:  #9aa3c7;
    --accent:    #5af2ff;
    --accent-2:  #f29a5a;
    --ok:        #4ade80;
    --warn:      #fbbf24;
    --err:       #f87171;
    --border:    #1f2748;
  }
  * { box-sizing: border-box; }
  html, body {
    margin: 0; padding: 0;
    background: var(--bg);
    color: var(--text);
    font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
    -webkit-font-smoothing: antialiased;
  }
  .wrap { max-width: 720px; margin: 0 auto; padding: 16px 14px 80px; }
  header {
    display: flex; justify-content: space-between; align-items: baseline;
    padding: 6px 2px 18px;
    border-bottom: 1px solid var(--border);
    margin-bottom: 16px;
  }
  header h1 {
    margin: 0; font-size: 18px; letter-spacing: 2px;
    color: var(--accent);
    font-weight: 600;
  }
  header .meta { font-size: 13px; color: var(--text-dim); text-align: right; }
  header .meta .time { font-size: 18px; color: var(--text); display: block; }
  .card {
    background: linear-gradient(180deg, var(--panel) 0%, var(--panel-2) 100%);
    border: 1px solid var(--border);
    border-radius: 14px;
    padding: 16px 14px;
    margin-bottom: 14px;
    box-shadow: 0 1px 0 rgba(255,255,255,0.02) inset, 0 4px 16px rgba(0,0,0,0.25);
  }
  .card h2 {
    margin: 0 0 10px;
    font-size: 12px;
    color: var(--accent);
    letter-spacing: 2px;
    text-transform: uppercase;
  }
  .card pre {
    margin: 0;
    white-space: pre-wrap;
    word-break: break-word;
    font-family: inherit;
    font-size: 14px;
    line-height: 1.5;
    color: var(--text);
  }
  .skel {
    height: 12px; background: var(--border); border-radius: 6px; margin: 6px 0;
    animation: pulse 1.2s ease-in-out infinite;
  }
  .skel.short { width: 60%; }
  .skel.med   { width: 80%; }
  @keyframes pulse { 0%,100% { opacity: 0.4; } 50% { opacity: 0.8; } }
  .footer {
    text-align: center;
    color: var(--text-dim);
    font-size: 11px;
    margin-top: 24px;
  }
  .refresh {
    position: fixed; right: 14px; bottom: 14px;
    background: var(--accent); color: var(--bg);
    border: none; border-radius: 999px;
    width: 52px; height: 52px;
    font-size: 22px; font-weight: 700;
    cursor: pointer;
    box-shadow: 0 6px 18px rgba(90, 242, 255, 0.35);
  }
  .refresh:active { transform: scale(0.95); }
  .err { color: var(--err); }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <h1>J.A.R.V.I.S · DASHBOARD</h1>
    <div class="meta">
      <span class="time" id="time">--:--</span>
      <span id="date">cargando…</span>
    </div>
  </header>

  <div class="card">
    <h2>📅 Hoy</h2>
    <pre id="calendar"><div class="skel med"></div><div class="skel short"></div><div class="skel med"></div></pre>
  </div>

  <div class="card">
    <h2>🎯 Plan de 90 días</h2>
    <pre id="plan"><div class="skel med"></div><div class="skel short"></div></pre>
  </div>

  <div class="card">
    <h2>📰 Noticias</h2>
    <pre id="news"><div class="skel med"></div><div class="skel med"></div><div class="skel short"></div></pre>
  </div>

  <div class="card" style="text-align:center;">
    <a id="portal-link" href="#" style="color:var(--accent);text-decoration:none;font-size:14px;font-weight:600;">
      🎯 Abrir Portal ByteNova (plan 90 días) →
    </a>
  </div>

  <div class="footer">Actualización automática cada 60 s · pull-to-refresh activo</div>
</div>

<button class="refresh" id="refresh" title="Refrescar">⟳</button>

<script>
  // Token comes from the URL the user opened — propagate it on every fetch.
  const TOKEN = new URLSearchParams(location.search).get('token') || '';
  document.getElementById('portal-link').href = '/portal?token=' + encodeURIComponent(TOKEN);
  const $ = (id) => document.getElementById(id);

  async function tick() {
    try {
      const r = await fetch('/api/all?token=' + encodeURIComponent(TOKEN), { cache: 'no-store' });
      if (!r.ok) throw new Error('HTTP ' + r.status);
      const data = await r.json();
      $('time').textContent     = data.time || '--:--';
      $('date').textContent     = data.date || '';
      $('calendar').textContent = data.calendar || 'sin datos';
      $('plan').textContent     = data.plan || 'sin datos';
      $('news').textContent     = data.news || 'sin datos';
    } catch (e) {
      $('time').textContent = '!!';
      $('date').innerHTML   = '<span class="err">' + (e.message || 'error de red') + '</span>';
    }
  }
  tick();
  setInterval(tick, 60000);
  $('refresh').addEventListener('click', tick);
</script>
</body>
</html>
"""


_PHONE_HTML = r"""<!doctype html>
<html lang="es">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover,maximum-scale=1,user-scalable=no">
<meta name="theme-color" content="#0b1020">
<title>JARVIS · Voz</title>
<style>
  :root {
    --bg: #0b1020; --panel: #121835; --text: #e6ecff; --text-dim: #9aa3c7;
    --accent: #5af2ff; --ok: #4ade80; --warn: #fbbf24; --err: #f87171;
    --border: #1f2748;
  }
  * { box-sizing: border-box; -webkit-tap-highlight-color: transparent; user-select: none; }
  html, body { margin: 0; padding: 0; background: var(--bg); color: var(--text);
    font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
    height: 100dvh; overflow: hidden; }
  .wrap { display: flex; flex-direction: column; height: 100dvh; padding: 14px;
    max-width: 480px; margin: 0 auto; }
  header { display: flex; justify-content: space-between; align-items: baseline;
    padding: 4px 2px 14px; border-bottom: 1px solid var(--border); }
  header h1 { margin: 0; font-size: 16px; letter-spacing: 2px; color: var(--accent);
    font-weight: 600; }
  header .status { font-size: 12px; color: var(--text-dim); }
  .log { flex: 1; overflow-y: auto; padding: 16px 4px; font-size: 14px;
    line-height: 1.5; color: var(--text-dim); }
  .log .you { color: var(--accent); margin: 8px 0; }
  .log .jarvis { color: var(--text); margin: 8px 0; }
  .log .err { color: var(--err); margin: 8px 0; }
  .mic-wrap { display: flex; justify-content: center; align-items: center;
    padding: 24px 0 12px; }
  .mic {
    width: 140px; height: 140px; border-radius: 50%;
    background: linear-gradient(180deg, #1a2356 0%, #0e1230 100%);
    border: 2px solid var(--border);
    display: flex; align-items: center; justify-content: center;
    font-size: 60px; color: var(--accent);
    transition: transform 0.1s, box-shadow 0.2s, border-color 0.2s;
    cursor: pointer;
    /* Prevent the browser from claiming touches for scroll/zoom. */
    touch-action: none;
    -webkit-touch-callout: none;
  }
  .mic.idle:active { transform: scale(0.96); }
  .mic.recording {
    background: linear-gradient(180deg, #f87171 0%, #9c1a1a 100%);
    color: #fff; border-color: #f87171;
    box-shadow: 0 0 32px rgba(248, 113, 113, 0.6);
    animation: pulse-rec 1.2s ease-in-out infinite;
  }
  .mic.playing {
    background: linear-gradient(180deg, #1f2960 0%, #131a3d 100%);
    color: var(--ok); border-color: var(--ok);
    box-shadow: 0 0 24px rgba(74, 222, 128, 0.4);
  }
  .mic.disabled { opacity: 0.4; cursor: not-allowed; }
  @keyframes pulse-rec {
    0%, 100% { box-shadow: 0 0 20px rgba(248, 113, 113, 0.5); }
    50%      { box-shadow: 0 0 40px rgba(248, 113, 113, 0.8); }
  }
  .hint { text-align: center; color: var(--text-dim); font-size: 13px;
    padding-bottom: 18px; }
  .err-bar { background: rgba(248,113,113,0.12); color: var(--err);
    padding: 8px 12px; border-radius: 8px; font-size: 13px; margin: 8px 0; }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <h1>J.A.R.V.I.S · VOZ</h1>
    <div class="status" id="status">Tocar y mantener</div>
  </header>
  <div class="log" id="log">
    <div style="color: var(--text-dim); font-size: 13px;">
      Mantén presionado el micrófono para hablar.<br>
      Suelta para enviar a JARVIS.
    </div>
  </div>
  <div class="mic-wrap">
    <div class="mic idle" id="mic">🎙</div>
  </div>
  <div class="hint">Push-to-talk · 16 kHz mono</div>
</div>

<script>
const TOKEN = new URLSearchParams(location.search).get('token') || '';
const SAMPLE_RATE = 16000;
const RESPONSE_SAMPLE_RATE = 24000;

const $mic = document.getElementById('mic');
const $status = document.getElementById('status');
const $log = document.getElementById('log');

function log(cls, msg) {
  const el = document.createElement('div');
  el.className = cls;
  el.textContent = msg;
  $log.appendChild(el);
  $log.scrollTop = $log.scrollHeight;
}

let audioCtx = null;          // shared, 16 kHz
let micStream = null;
let recorder = null;
let recBuffer = [];           // Float32 samples while recording
let isRecording = false;
let isBusy = false;           // either recording or waiting for response
// If the user releases the button while we're still waiting for mic permission
// (first-tap-of-the-page latency), we mark this so the moment recording does
// kick off, we stop & send immediately instead of being stuck recording forever.
let pendingStopAfterStart = false;

// Must be called SYNCHRONOUSLY from the pointer event handler — otherwise
// mobile Chrome loses the user-gesture context across the await boundary
// and AudioContext.resume() hangs forever.
function kickAudioContextSync() {
  if (!audioCtx) {
    // DON'T force 16 kHz here. The mic is downsampled to 16 kHz in JS later.
    // Forcing the AudioContext to 16 kHz means JARVIS's 24 kHz response gets
    // resampled by the browser engine (poorly on mobile Chrome) → choppy audio.
    // Running the context at the device's native rate (usually 48 kHz) gives
    // the browser a high-quality resampler for both directions.
    audioCtx = new (window.AudioContext || window.webkitAudioContext)();
    log('jarvis', '🎵 AudioContext nativo @ ' + audioCtx.sampleRate + ' Hz, state=' + audioCtx.state);
  }
  if (audioCtx.state === 'suspended') {
    // Fire-and-forget on purpose. We don't await — Chrome will eventually
    // flip the state to 'running' before getUserMedia returns.
    audioCtx.resume().then(
      () => log('jarvis', '🎵 AudioContext resumed → ' + audioCtx.state),
      (e) => log('err', '⚠ AudioContext resume falló: ' + e.message)
    );
  }
  return audioCtx;
}

async function checkMicPermission() {
  // Permissions API tells us if the user previously denied mic without showing UI.
  if (!navigator.permissions || !navigator.permissions.query) {
    log('jarvis', 'ℹ Permissions API no disponible');
    return 'unknown';
  }
  try {
    const status = await navigator.permissions.query({ name: 'microphone' });
    log('jarvis', '🔐 Permiso micrófono: ' + status.state);
    return status.state;   // 'granted' | 'denied' | 'prompt'
  } catch (e) {
    log('jarvis', 'ℹ permissions.query no soporta microphone: ' + e.message);
    return 'unknown';
  }
}

async function ensureMic() {
  if (micStream) return micStream;

  const perm = await checkMicPermission();
  if (perm === 'denied') {
    throw new Error(
      'Permiso del micrófono BLOQUEADO para este sitio. ' +
      'Toca el candado al lado de la URL → Permisos → Micrófono → cambiar a Permitir, ' +
      'luego recarga la página.'
    );
  }

  // Timeout: getUserMedia should resolve in <2s normally. If it hangs longer,
  // we want a clear error instead of an infinite spinner.
  const getMicPromise = navigator.mediaDevices.getUserMedia({
    audio: {
      // No forcemos sampleRate aquí — el navegador la elige según el HW
      // (suele ser 48 kHz). Hacemos downsample manual a 16 kHz antes de enviar.
      channelCount: 1,
      echoCancellation: true,
      noiseSuppression: true,
    },
    video: false,
  });

  const timeoutPromise = new Promise((_, reject) =>
    setTimeout(() => reject(new Error(
      'Timeout 10s esperando getUserMedia. El permiso probablemente está bloqueado en silencio. ' +
      'Revisa el candado de la URL → Permisos → Micrófono.'
    )), 10000)
  );

  log('jarvis', '🎤 Solicitando acceso al micrófono...');
  micStream = await Promise.race([getMicPromise, timeoutPromise]);
  log('jarvis', '✅ Mic concedido');
  return micStream;
}

// Downsample Float32 PCM from sourceRate to targetRate (linear).
function downsample(float32, sourceRate, targetRate) {
  if (sourceRate === targetRate) return float32;
  const ratio = sourceRate / targetRate;
  const newLen = Math.round(float32.length / ratio);
  const out = new Float32Array(newLen);
  for (let i = 0; i < newLen; i++) {
    out[i] = float32[Math.floor(i * ratio)];
  }
  return out;
}

function float32ToInt16(buf) {
  const out = new Int16Array(buf.length);
  for (let i = 0; i < buf.length; i++) {
    const s = Math.max(-1, Math.min(1, buf[i]));
    out[i] = s < 0 ? s * 0x8000 : s * 0x7FFF;
  }
  return out;
}

async function startRecording() {
  if (isBusy) return;
  isBusy = true;
  pendingStopAfterStart = false;
  recBuffer = [];
  log('jarvis', '🎬 startRecording: estado audioCtx=' + (audioCtx ? audioCtx.state : 'null'));
  try {
    if (!audioCtx) kickAudioContextSync();
    await ensureMic();
    const source = audioCtx.createMediaStreamSource(micStream);
    recorder = audioCtx.createScriptProcessor(4096, 1, 1);
    recorder.onaudioprocess = (e) => {
      const ch = e.inputBuffer.getChannelData(0);
      recBuffer.push(new Float32Array(ch));
    };
    source.connect(recorder);
    recorder.connect(audioCtx.destination);
    isRecording = true;
    $mic.classList.remove('idle', 'playing');
    $mic.classList.add('recording');
    $status.textContent = 'Grabando…';

    // Race resolution: if the user already released the button while we were
    // still asking for mic permission, immediately end the recording.
    if (pendingStopAfterStart) {
      log('jarvis', '⏪ El usuario soltó antes de que arrancara — auto-stop');
      pendingStopAfterStart = false;
      // Tiny wait so the recorder captures at least one frame (avoids the
      // "<300ms — too short" early-exit).
      setTimeout(() => { stopRecordingAndSend(); }, 400);
    }
  } catch (e) {
    isBusy = false;
    pendingStopAfterStart = false;
    log('err', '⚠ No se pudo iniciar el micrófono: ' + e.message);
    $status.textContent = 'Error';
    $mic.classList.remove('recording', 'playing');
    $mic.classList.add('idle');
  }
}

async function stopRecordingAndSend() {
  if (!isRecording) {
    // Mic acquisition still in flight — flag so startRecording will auto-stop
    // as soon as it finishes spinning up.
    if (isBusy) {
      pendingStopAfterStart = true;
      log('jarvis', '⏳ Aún esperando el mic — programado auto-stop');
    }
    return;
  }
  isRecording = false;
  try { recorder.disconnect(); } catch {}
  $mic.classList.remove('recording');
  $mic.classList.add('disabled');
  $status.textContent = 'Enviando…';

  // Concatenate Float32 chunks, downsample to 16 kHz, convert to Int16.
  const total = recBuffer.reduce((n, b) => n + b.length, 0);
  if (total < SAMPLE_RATE * 0.3) {  // <300 ms → too short, probably accidental tap
    isBusy = false;
    $mic.classList.remove('disabled');
    $mic.classList.add('idle');
    $status.textContent = 'Mantén apretado más tiempo';
    return;
  }
  const merged = new Float32Array(total);
  let off = 0;
  for (const b of recBuffer) { merged.set(b, off); off += b.length; }
  recBuffer = [];

  const ds = downsample(merged, audioCtx.sampleRate, SAMPLE_RATE);
  const i16 = float32ToInt16(ds);

  log('you', '🗣 ' + (i16.length / SAMPLE_RATE).toFixed(1) + ' s enviados');
  $status.textContent = 'JARVIS pensando…';

  try {
    const r = await fetch('/api/speak?token=' + encodeURIComponent(TOKEN), {
      method: 'POST',
      headers: { 'Content-Type': 'audio/pcm' },
      body: i16.buffer,
    });
    if (!r.ok) {
      let detail = '';
      try { detail = (await r.json()).error || ''; } catch {}
      throw new Error('HTTP ' + r.status + (detail ? ' · ' + detail : ''));
    }
    const buf = await r.arrayBuffer();
    if (buf.byteLength === 0) {
      log('err', '⚠ JARVIS no respondió. Intenta de nuevo.');
      $status.textContent = 'Sin respuesta';
    } else {
      await playPcm(buf, RESPONSE_SAMPLE_RATE);
      log('jarvis', '🤖 (audio reproducido — ' +
        (buf.byteLength / 2 / RESPONSE_SAMPLE_RATE).toFixed(1) + ' s)');
      $status.textContent = 'Tocar y mantener';
    }
  } catch (e) {
    log('err', '⚠ ' + e.message);
    $status.textContent = 'Error';
  } finally {
    isBusy = false;
    $mic.classList.remove('disabled', 'playing');
    $mic.classList.add('idle');
  }
}

async function playPcm(arrayBuffer, sampleRate) {
  const i16 = new Int16Array(arrayBuffer);
  const f32 = new Float32Array(i16.length);
  for (let i = 0; i < i16.length; i++) f32[i] = i16[i] / 0x8000;

  if (!audioCtx) kickAudioContextSync();
  const audioBuffer = audioCtx.createBuffer(1, f32.length, sampleRate);
  audioBuffer.copyToChannel(f32, 0);
  const src = audioCtx.createBufferSource();
  src.buffer = audioBuffer;
  src.connect(audioCtx.destination);
  $mic.classList.remove('idle');
  $mic.classList.add('playing');
  $status.textContent = 'JARVIS hablando…';
  await new Promise(resolve => { src.onended = resolve; src.start(); });
}

// Verbose diagnostic banner — surface everything so we can debug from the phone.
log('jarvis', '🧪 JS cargado. UA: ' + navigator.userAgent.slice(0, 80));
if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
  log('err', '⚠ navigator.mediaDevices.getUserMedia NO existe en este navegador.');
}
if (!window.isSecureContext) {
  log('err', '⚠ isSecureContext = false. El navegador NO permitirá el mic.');
} else {
  log('jarvis', '✅ isSecureContext OK · HTTPS válido');
}

// Pointer events handle both touch and mouse uniformly.
// IMPORTANT: passive:false so preventDefault works to suppress scroll/long-press.
let pointerActive = false;
let pointerCount  = 0;

function onDown(e) {
  pointerCount++;
  log('jarvis', '👆 pointerdown #' + pointerCount + ' (' + (e.pointerType || 'unknown') + ')');
  try { e.preventDefault(); } catch {}
  if (isBusy || pointerActive) {
    log('err', '   ignorado: isBusy=' + isBusy + ' pointerActive=' + pointerActive);
    return;
  }
  // CRITICAL: kick the AudioContext synchronously here, while we still have
  // the user-gesture flag. Doing it inside the async startRecording() makes
  // mobile Chrome hang on resume().
  kickAudioContextSync();
  pointerActive = true;
  startRecording();
}

function onUp(e) {
  if (!pointerActive) return;
  log('jarvis', '☝ pointerup');
  try { e.preventDefault(); } catch {}
  pointerActive = false;
  stopRecordingAndSend();
}

function onCancel(e) {
  if (!pointerActive) return;
  log('jarvis', '✋ pointercancel');
  pointerActive = false;
  stopRecordingAndSend();
}

// PointerEvents handle BOTH touch and mouse uniformly — do NOT also bind
// touchstart/mousedown or you'll get duplicate fires on touch devices.
$mic.addEventListener('pointerdown',   onDown,   { passive: false });
$mic.addEventListener('pointerup',     onUp,     { passive: false });
$mic.addEventListener('pointercancel', onCancel, { passive: false });
$mic.addEventListener('pointerleave',  onCancel, { passive: false });
</script>
</body>
</html>
"""


@app.get("/phone", response_class=HTMLResponse)
async def phone(request: Request) -> HTMLResponse:
    qp = request.query_params.get("token")
    if qp != TOKEN:
        return HTMLResponse(
            content=(
                "<html><body style='font-family:sans-serif;background:#0b1020;"
                "color:#e6ecff;padding:32px;'>"
                "<h2>JARVIS · Voz</h2><p>Token inválido.</p></body></html>"
            ),
            status_code=401,
        )
    return HTMLResponse(content=_PHONE_HTML)


_PORTAL_HTML = r"""<!doctype html>
<html lang="es">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#0b1020">
<title>ByteNova · Portal</title>
<style>
  :root {
    --bg:#0b1020; --panel:#121835; --panel2:#0f1430; --text:#e6ecff;
    --dim:#9aa3c7; --accent:#5af2ff; --accent2:#7c5cff; --ok:#4ade80;
    --warn:#fbbf24; --err:#f87171; --border:#1f2748;
  }
  * { box-sizing:border-box; -webkit-tap-highlight-color:transparent; }
  html,body { margin:0; padding:0; background:var(--bg); color:var(--text);
    font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif; }
  .wrap { max-width:760px; margin:0 auto; padding:16px 14px 96px; }
  header { display:flex; justify-content:space-between; align-items:baseline;
    padding:6px 2px 16px; border-bottom:1px solid var(--border); margin-bottom:16px; }
  header h1 { margin:0; font-size:17px; letter-spacing:2px; color:var(--accent); font-weight:700; }
  header .meta { font-size:12px; color:var(--dim); text-align:right; }
  header .meta .big { font-size:16px; color:var(--text); display:block; }
  .card { background:linear-gradient(180deg,var(--panel),var(--panel2));
    border:1px solid var(--border); border-radius:14px; padding:16px 14px; margin-bottom:14px; }
  .card h2 { margin:0 0 12px; font-size:12px; color:var(--accent); letter-spacing:2px; text-transform:uppercase; }
  /* Funnel */
  .funnel-row { display:flex; align-items:center; gap:10px; margin:8px 0; }
  .funnel-label { width:130px; font-size:13px; color:var(--dim); flex-shrink:0; }
  .funnel-bar-wrap { flex:1; background:var(--border); border-radius:6px; height:26px; position:relative; overflow:hidden; }
  .funnel-bar { height:100%; background:linear-gradient(90deg,var(--accent2),var(--accent));
    border-radius:6px; min-width:2px; transition:width .4s; }
  .funnel-count { position:absolute; right:8px; top:50%; transform:translateY(-50%);
    font-size:13px; font-weight:700; color:var(--text); }
  /* Ritual */
  .ritual { display:flex; flex-direction:column; gap:14px; }
  .ritual-item .ritual-top { display:flex; justify-content:space-between; align-items:center; margin-bottom:6px; }
  .ritual-item .name { font-size:14px; }
  .ritual-item .val { font-size:14px; font-weight:700; }
  .ritual-item .val.done { color:var(--ok); }
  .ritual-bar-wrap { background:var(--border); border-radius:6px; height:10px; overflow:hidden; }
  .ritual-bar { height:100%; background:var(--ok); border-radius:6px; transition:width .3s; }
  .ritual-btns { display:flex; gap:8px; margin-top:8px; }
  .ritual-btns button { flex:1; background:var(--panel); color:var(--text); border:1px solid var(--border);
    border-radius:8px; padding:8px; font-size:16px; font-weight:700; cursor:pointer; }
  .ritual-btns button:active { transform:scale(.96); }
  .ritual-btns button.plus { border-color:var(--ok); color:var(--ok); }
  /* Prospects */
  table { width:100%; border-collapse:collapse; font-size:13px; }
  th,td { text-align:left; padding:8px 6px; border-bottom:1px solid var(--border); }
  th { color:var(--dim); font-weight:600; font-size:11px; text-transform:uppercase; }
  td .pname { font-weight:600; }
  td .psub { color:var(--dim); font-size:11px; }
  select { background:var(--panel); color:var(--text); border:1px solid var(--border);
    border-radius:6px; padding:5px; font-size:12px; }
  .del { background:none; border:none; color:var(--err); cursor:pointer; font-size:16px; }
  .addform { display:flex; flex-direction:column; gap:8px; margin-top:6px; }
  .addform input { background:var(--panel); color:var(--text); border:1px solid var(--border);
    border-radius:8px; padding:10px; font-size:14px; }
  .addform button { background:var(--accent); color:var(--bg); border:none; border-radius:8px;
    padding:11px; font-size:14px; font-weight:700; cursor:pointer; }
  .addform button:active { transform:scale(.98); }
  .empty { color:var(--dim); font-size:13px; padding:10px 4px; }
  .err { color:var(--err); font-size:12px; }
  .refresh { position:fixed; right:14px; bottom:14px; background:var(--accent); color:var(--bg);
    border:none; border-radius:999px; width:52px; height:52px; font-size:22px; font-weight:700;
    cursor:pointer; box-shadow:0 6px 18px rgba(90,242,255,.35); }
  .navlink { color:var(--accent); font-size:12px; text-decoration:none; }
  .msg-btn { background:none; border:none; color:var(--accent); cursor:pointer; font-size:15px; padding:2px 4px; }
  /* Messages modal */
  .modal-bg { position:fixed; inset:0; background:rgba(0,0,0,.78); display:none;
    align-items:center; justify-content:center; padding:14px; z-index:50; }
  .modal-bg.show { display:flex; }
  .modal { background:var(--panel); border:1px solid var(--border); border-radius:14px;
    max-width:560px; width:100%; max-height:88vh; overflow-y:auto; padding:18px 16px; }
  .modal h3 { margin:0 0 4px; font-size:15px; color:var(--accent); }
  .modal .sub { color:var(--dim); font-size:12px; margin-bottom:14px; }
  .msg-block { margin-bottom:14px; }
  .msg-block .lbl { font-size:11px; color:var(--accent2); text-transform:uppercase;
    letter-spacing:1px; margin-bottom:5px; display:flex; justify-content:space-between; align-items:center; }
  .msg-block .txt { background:var(--panel2); border:1px solid var(--border); border-radius:8px;
    padding:10px; font-size:13px; line-height:1.5; white-space:pre-wrap; }
  .msg-block .copy { background:none; border:1px solid var(--accent); color:var(--accent);
    border-radius:6px; padding:3px 9px; font-size:11px; cursor:pointer; }
  .msg-block .charcount { color:var(--dim); font-size:10px; margin-top:3px; }
  .modal .modal-actions { display:flex; gap:8px; margin-top:8px; }
  .modal .modal-actions button { flex:1; border:none; border-radius:8px; padding:10px;
    font-size:13px; font-weight:600; cursor:pointer; }
  .modal .regen { background:var(--panel2); color:var(--accent); border:1px solid var(--accent); }
  .modal .closebtn { background:var(--border); color:var(--text); }
  /* Inbox */
  .inbox-item { display:flex; flex-direction:column; gap:2px; padding:10px 6px;
    border-bottom:1px solid var(--border); }
  .inbox-item:last-child { border-bottom:none; }
  .inbox-item .ihead { display:flex; justify-content:space-between; gap:8px; align-items:baseline; }
  .inbox-item .ifrom { font-weight:600; font-size:13px; }
  .inbox-item .idate { color:var(--dim); font-size:11px; flex-shrink:0; }
  .inbox-item .isubj { font-size:13px; color:var(--text); }
  .inbox-item .isnip { font-size:12px; color:var(--dim); }
  .inbox-item.cal { background:rgba(74,222,128,.08); border-left:3px solid var(--ok);
    padding-left:8px; border-radius:0 6px 6px 0; }
  .inbox-item .badge { display:inline-block; background:var(--ok); color:var(--bg);
    font-size:9px; font-weight:700; padding:1px 7px; border-radius:999px; margin-left:6px;
    vertical-align:middle; }
  .inbox-item .badge.li { background:var(--accent); }
  .inbox-item .badge.sig { background:var(--warn); }
  .inbox-item .dot { display:inline-block; width:7px; height:7px; border-radius:50%;
    background:var(--accent); margin-right:5px; }
  .inbox-group-label { font-size:11px; color:var(--accent2); text-transform:uppercase;
    letter-spacing:1px; margin:14px 0 4px; }
  .inbox-group-label.first { margin-top:0; }
  .noise-toggle { color:var(--dim); font-size:12px; cursor:pointer; padding:10px 4px;
    text-align:center; border-top:1px solid var(--border); margin-top:8px; }
  .filter-edit { display:flex; flex-direction:column; gap:4px; }
  .filter-edit label { font-size:12px; color:var(--dim); margin-top:8px; }
  .filter-edit textarea { background:var(--panel2); color:var(--text); border:1px solid var(--border);
    border-radius:8px; padding:9px; font-size:12px; font-family:inherit; min-height:54px; resize:vertical; }
  .filter-edit button { background:var(--accent); color:var(--bg); border:none; border-radius:8px;
    padding:11px; font-size:13px; font-weight:700; cursor:pointer; margin-top:10px; }
  .filter-edit button:active { transform:scale(.98); }
  .filter-saved { color:var(--ok); font-size:12px; }
  /* Acciones de hoy */
  .action-item { border-left:3px solid var(--dim); padding:9px 10px; margin:7px 0;
    background:var(--panel2); border-radius:0 8px 8px 0; }
  .action-item.alta  { border-left-color:var(--err); }
  .action-item.media { border-left-color:var(--warn); }
  .action-item.info  { border-left-color:var(--ok); }
  .action-item .atitle { font-size:13px; font-weight:700; }
  .action-item .adetail { font-size:12px; color:var(--dim); margin-top:2px; line-height:1.4; }
  .action-item .anames { font-size:11px; color:var(--accent); margin-top:4px; }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <h1>BYTENOVA · PORTAL</h1>
    <div class="meta">
      <span class="big" id="planday">Día —</span>
      <span id="planweek">Semana —</span>
    </div>
  </header>

  <div class="card">
    <h2>📋 Acciones de hoy</h2>
    <div id="actions"><div class="empty">Cargando…</div></div>
  </div>

  <div class="card">
    <h2>🎯 Embudo de ventas</h2>
    <div id="funnel"><div class="empty">Cargando…</div></div>
  </div>

  <div class="card">
    <h2>🔁 Ritual de hoy</h2>
    <div class="ritual" id="ritual"><div class="empty">Cargando…</div></div>
  </div>

  <div class="card">
    <h2>👥 Prospectos</h2>
    <div id="prospects"><div class="empty">Cargando…</div></div>
    <div class="addform">
      <input id="f_name"    placeholder="Nombre del prospecto *">
      <input id="f_company" placeholder="Empresa">
      <input id="f_role"    placeholder="Cargo (ej. Gerente de Operaciones)">
      <button id="addbtn">+ Añadir prospecto</button>
      <div class="err" id="adderr"></div>
    </div>
  </div>

  <div class="card">
    <h2>📨 Bandeja ByteNova</h2>
    <div id="inbox"><div class="empty">Cargando…</div></div>
  </div>

  <div class="card">
    <h2>⚙️ Filtros de la bandeja</h2>
    <div class="filter-edit">
      <label>Palabras de OPORTUNIDAD (en el asunto → se resalta)</label>
      <textarea id="f_opp" placeholder="reunión, agendar, cotización…"></textarea>
      <label>Remitentes de RUIDO (correo del remitente → se oculta)</label>
      <textarea id="f_nsend" placeholder="accounts.google.com, base44.com…"></textarea>
      <label>Palabras de RUIDO (en el asunto → se oculta)</label>
      <textarea id="f_nkw" placeholder="newsletter, alerta de seguridad…"></textarea>
      <button id="savefilters">Guardar filtros</button>
      <div class="err" id="filtererr"></div>
      <div class="filter-saved" id="filterok"></div>
    </div>
  </div>

  <div style="text-align:center;margin-top:18px;">
    <a class="navlink" id="dashlink" href="#">← Volver al dashboard</a>
  </div>
</div>
<button class="refresh" id="refresh" title="Refrescar">⟳</button>

<div class="modal-bg" id="modalbg">
  <div class="modal">
    <h3 id="modal-title">Mensajes</h3>
    <div class="sub" id="modal-sub"></div>
    <div id="modal-body"></div>
    <div class="modal-actions">
      <button class="regen" id="modal-regen">↻ Regenerar</button>
      <button class="closebtn" id="modal-close">Cerrar</button>
    </div>
  </div>
</div>

<script>
const TOKEN = new URLSearchParams(location.search).get('token') || '';
const $ = (id) => document.getElementById(id);
const RITUAL_NAMES = { solicitudes:'Solicitudes', seguimientos:'Seguimientos', comentarios:'Comentarios' };
let currentProspects = [];
let currentMessages = null;
let modalProspectId = null;
const STAGE_OPTS = [
  ['identified','Identificado'], ['request_sent','Solicitud enviada'],
  ['accepted','Aceptada'], ['conversation','Conversación'],
  ['meeting','Reunión'], ['client','Cliente'], ['lost','Perdido'],
];

$('dashlink').href = '/?token=' + encodeURIComponent(TOKEN);

function api(path, opts) {
  const sep = path.includes('?') ? '&' : '?';
  return fetch(path + sep + 'token=' + encodeURIComponent(TOKEN),
    Object.assign({ cache:'no-store' }, opts || {}));
}

async function load() {
  try {
    const r = await api('/api/portal/data');
    if (!r.ok) throw new Error('HTTP ' + r.status);
    render(await r.json());
    loadActions();  // actions derive from portal data → refresh together
  } catch (e) {
    $('funnel').innerHTML = '<div class="err">Error: ' + (e.message||e) + '</div>';
  }
}

async function loadActions() {
  try {
    const r = await api('/api/portal/actions');
    const d = await r.json();
    if (!r.ok) throw new Error(d.error || ('HTTP ' + r.status));
    renderActions(d);
  } catch (e) {
    $('actions').innerHTML = '<div class="err">Error: ' + (e.message||e) + '</div>';
  }
}

function renderActions(d) {
  const a = d.actions || [];
  if (!a.length) {
    $('actions').innerHTML = '<div class="empty">Sin acciones pendientes. Añade ' +
      'prospectos y registra tu ritual para que JARVIS te guíe cada día.</div>';
    return;
  }
  $('actions').innerHTML = a.map(x => {
    const names = (x.names && x.names.length)
      ? '<div class="anames">' + x.names.map(esc).join('  ·  ') + '</div>' : '';
    return '<div class="action-item ' + esc(x.severity) + '">' +
      '<div class="atitle">' + esc(x.title) + '</div>' +
      '<div class="adetail">' + esc(x.detail) + '</div>' + names +
    '</div>';
  }).join('');
}

function render(d) {
  // Plan position
  $('planday').textContent  = 'Día ' + d.plan.day + '/' + d.plan.total;
  $('planweek').textContent = 'Semana ' + d.plan.week;

  // Funnel — bar width relative to the largest "reached" value.
  const maxReached = Math.max(1, ...d.funnel.map(f => f.reached));
  $('funnel').innerHTML = d.funnel.map(f => {
    const pct = Math.round((f.reached / maxReached) * 100);
    return '<div class="funnel-row">' +
      '<div class="funnel-label">' + f.label + '</div>' +
      '<div class="funnel-bar-wrap">' +
        '<div class="funnel-bar" style="width:' + pct + '%"></div>' +
        '<div class="funnel-count">' + f.reached + '</div>' +
      '</div></div>';
  }).join('') + (d.lost ? '<div class="empty">Perdidos: ' + d.lost + '</div>' : '');

  // Ritual
  $('ritual').innerHTML = Object.keys(d.ritual).map(k => {
    const it = d.ritual[k];
    const pct = Math.min(100, Math.round((it.done / it.target) * 100));
    const done = it.done >= it.target;
    return '<div class="ritual-item">' +
      '<div class="ritual-top"><span class="name">' + (RITUAL_NAMES[k]||k) + '</span>' +
      '<span class="val ' + (done?'done':'') + '">' + it.done + ' / ' + it.target + (done?' ✓':'') + '</span></div>' +
      '<div class="ritual-bar-wrap"><div class="ritual-bar" style="width:' + pct + '%"></div></div>' +
      '<div class="ritual-btns">' +
        '<button data-k="' + k + '" data-d="-1">−</button>' +
        '<button class="plus" data-k="' + k + '" data-d="1">+1</button>' +
      '</div></div>';
  }).join('');
  document.querySelectorAll('.ritual-btns button').forEach(b => {
    b.onclick = () => bumpRitual(b.dataset.k, parseInt(b.dataset.d));
  });

  // Prospects
  currentProspects = d.prospects;
  if (!d.prospects.length) {
    $('prospects').innerHTML = '<div class="empty">Sin prospectos aún. Añade el primero abajo.</div>';
  } else {
    const rows = d.prospects.map(p => {
      const opts = STAGE_OPTS.map(([v,l]) =>
        '<option value="' + v + '"' + (p.status===v?' selected':'') + '>' + l + '</option>').join('');
      const hasMsg = p.messages ? ' title="Mensajes generados"' : '';
      const msgIcon = p.messages ? '✉️' : '✍️';
      return '<tr>' +
        '<td><div class="pname">' + esc(p.name) + '</div>' +
        '<div class="psub">' + esc(p.company||'') + (p.role?' · '+esc(p.role):'') + '</div></td>' +
        '<td><select data-id="' + p.id + '">' + opts + '</select></td>' +
        '<td style="white-space:nowrap;">' +
          '<button class="msg-btn" data-id="' + p.id + '"' + hasMsg + '>' + msgIcon + '</button>' +
          '<button class="del" data-id="' + p.id + '">🗑</button>' +
        '</td>' +
      '</tr>';
    }).join('');
    $('prospects').innerHTML =
      '<table><thead><tr><th>Prospecto</th><th>Estado</th><th></th></tr></thead>' +
      '<tbody>' + rows + '</tbody></table>';
    document.querySelectorAll('#prospects select').forEach(s => {
      s.onchange = () => updateProspect(s.dataset.id, { status: s.value });
    });
    document.querySelectorAll('#prospects .del').forEach(b => {
      b.onclick = () => { if (confirm('¿Eliminar prospecto?')) delProspect(b.dataset.id); };
    });
    document.querySelectorAll('#prospects .msg-btn').forEach(b => {
      b.onclick = () => openMessages(b.dataset.id);
    });
  }
}

// ---- Messages modal ----
function openMessages(id) {
  const p = currentProspects.find(x => x.id === id);
  if (!p) return;
  modalProspectId = id;
  $('modal-title').textContent = 'Mensajes — ' + p.name;
  $('modalbg').classList.add('show');
  if (p.messages && p.messages.connection) {
    showMessages(p.messages);  // cached — instant
  } else {
    generateMessages(id);      // first time — call Gemini
  }
}

async function generateMessages(id) {
  $('modal-sub').textContent = '';
  $('modal-body').innerHTML = '<div class="empty">⏳ JARVIS está redactando los mensajes con IA…</div>';
  try {
    const r = await api('/api/portal/prospect/' + id + '/messages', { method:'POST' });
    const d = await r.json();
    if (!r.ok || !d.ok) throw new Error(d.error || ('HTTP ' + r.status));
    showMessages(d.messages);
    load();  // refresh table so the icon flips to ✉️
  } catch (e) {
    $('modal-body').innerHTML = '<div class="err">Error: ' + (e.message||e) + '</div>';
  }
}

function showMessages(m) {
  currentMessages = m;
  $('modal-sub').textContent = 'Revisa, ajusta si quieres, y envía manualmente en LinkedIn.';
  const block = (key, lbl, txt, limit) => {
    const cc = limit ? '<div class="charcount">' + txt.length + ' / ' + limit + ' caracteres</div>' : '';
    return '<div class="msg-block"><div class="lbl"><span>' + lbl + '</span>' +
      '<button class="copy" data-key="' + key + '">Copiar</button></div>' +
      '<div class="txt">' + esc(txt) + '</div>' + cc + '</div>';
  };
  $('modal-body').innerHTML =
    block('connection', '1 · Solicitud de conexión', m.connection, 300) +
    block('followup',   '2 · Seguimiento (tras aceptar)', m.followup, 0) +
    block('pitch',      '3 · Cierre (si responde)', m.pitch, 0);
  document.querySelectorAll('#modal-body .copy').forEach(b => {
    b.onclick = async () => {
      try { await navigator.clipboard.writeText(currentMessages[b.dataset.key]); b.textContent = 'Copiado ✓'; }
      catch { b.textContent = 'Selecciona y copia'; }
    };
  });
}

$('modal-close').onclick = () => $('modalbg').classList.remove('show');
$('modal-regen').onclick = () => { if (modalProspectId) generateMessages(modalProspectId); };
$('modalbg').onclick = (e) => { if (e.target === $('modalbg')) $('modalbg').classList.remove('show'); };

function esc(s){ return (s||'').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c])); }

async function bumpRitual(key, delta) {
  await api('/api/portal/ritual/bump', {
    method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({ key, delta })
  });
  load();
}
async function updateProspect(id, patch) {
  await api('/api/portal/prospect/' + id, {
    method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify(patch)
  });
  load();
}
async function delProspect(id) {
  await api('/api/portal/prospect/' + id, { method:'DELETE' });
  load();
}
async function addProspect() {
  const name = $('f_name').value.trim();
  $('adderr').textContent = '';
  if (!name) { $('adderr').textContent = 'El nombre es obligatorio.'; return; }
  const r = await api('/api/portal/prospect', {
    method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({
      name, company: $('f_company').value.trim(), role: $('f_role').value.trim()
    })
  });
  if (r.ok) {
    $('f_name').value = ''; $('f_company').value = ''; $('f_role').value = '';
    load();
  } else {
    let m = 'error'; try { m = (await r.json()).error || m; } catch {}
    $('adderr').textContent = m;
  }
}

// ---- Bandeja (Gmail) ----
async function loadInbox() {
  try {
    const r = await api('/api/portal/inbox');
    const d = await r.json();
    if (!r.ok) throw new Error(d.error || ('HTTP ' + r.status));
    renderInbox(d);
  } catch (e) {
    $('inbox').innerHTML = '<div class="err">No pude leer Gmail: ' + (e.message||e) + '</div>';
  }
}
function inboxItemHTML(m) {
  const opp = m.priority === 'oportunidad';
  let badge = '';
  if (m.tag === 'RESERVA') badge = '<span class="badge">RESERVA</span>';
  else if (m.tag === 'SEÑAL') badge = '<span class="badge sig">SEÑAL</span>';
  const dot = m.unread ? '<span class="dot"></span>' : '';
  return '<div class="inbox-item' + (opp?' cal':'') + '">' +
    '<div class="ihead"><span class="ifrom">' + dot + esc(m.from_name) + badge + '</span>' +
    '<span class="idate">' + esc(m.date) + '</span></div>' +
    '<div class="isubj">' + esc(m.subject) + '</div>' +
    '<div class="isnip">' + esc((m.snippet||'').slice(0,130)) + '</div>' +
  '</div>';
}

function renderInbox(d) {
  const msgs = d.messages || [];
  if (!msgs.length) {
    $('inbox').innerHTML = '<div class="empty">Sin correos recientes. Cuando alguien agende ' +
      'por Calendly o te escriba a ByteNova, aparece aquí.</div>';
    return;
  }
  const opp   = msgs.filter(m => m.priority === 'oportunidad');
  const norm  = msgs.filter(m => m.priority === 'normal');
  const noise = msgs.filter(m => m.priority === 'ruido');

  let html = '';
  if (opp.length) {
    html += '<div class="inbox-group-label first">⭐ Oportunidades (' + opp.length + ')</div>';
    html += opp.map(inboxItemHTML).join('');
  }
  if (norm.length) {
    html += '<div class="inbox-group-label' + (opp.length?'':' first') + '">Correos (' + norm.length + ')</div>';
    html += norm.map(inboxItemHTML).join('');
  }
  if (!opp.length && !norm.length) {
    html += '<div class="empty">Nada accionable por ahora. Cuando llegue una reserva o ' +
      'un correo relevante, aparece aquí arriba.</div>';
  }
  if (noise.length) {
    html += '<div class="noise-toggle" id="noise-toggle">+ ' + noise.length +
      ' correos de ruido ocultos</div>';
    html += '<div id="noise-list" style="display:none;">' + noise.map(inboxItemHTML).join('') + '</div>';
  }
  $('inbox').innerHTML = html;

  const nt = $('noise-toggle');
  if (nt) nt.onclick = () => {
    const nl = $('noise-list');
    const show = nl.style.display === 'none';
    nl.style.display = show ? 'block' : 'none';
    nt.textContent = show ? '− ocultar ruido'
                          : '+ ' + noise.length + ' correos de ruido ocultos';
  };
}

// ---- Filtros editables ----
async function loadFilters() {
  try {
    const r = await api('/api/portal/filters');
    const f = await r.json();
    $('f_opp').value   = (f.opportunity_keywords || []).join(', ');
    $('f_nsend').value = (f.noise_senders || []).join(', ');
    $('f_nkw').value   = (f.noise_keywords || []).join(', ');
  } catch (e) {
    $('filtererr').textContent = 'No pude cargar los filtros: ' + (e.message||e);
  }
}
async function saveFilters() {
  $('filtererr').textContent = '';
  $('filterok').textContent = '';
  try {
    const r = await api('/api/portal/filters', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({
        opportunity_keywords: $('f_opp').value,
        noise_senders:        $('f_nsend').value,
        noise_keywords:       $('f_nkw').value,
      })
    });
    const d = await r.json();
    if (!r.ok || !d.ok) throw new Error(d.error || ('HTTP ' + r.status));
    $('filterok').textContent = '✓ Guardado. Refrescando bandeja…';
    loadInbox();
    setTimeout(() => { $('filterok').textContent = ''; }, 4000);
  } catch (e) {
    $('filtererr').textContent = 'Error: ' + (e.message||e);
  }
}

function refreshAll() { load(); loadInbox(); }

$('addbtn').onclick = addProspect;
$('savefilters').onclick = saveFilters;
$('refresh').onclick = refreshAll;
load();
loadInbox();
loadFilters();
setInterval(refreshAll, 90000);
</script>
</body>
</html>
"""


# ---------------------------------------------------------------------------
# ByteNova portal — 90-day plan funnel + ritual tracker
# ---------------------------------------------------------------------------
@app.get("/api/portal/data")
async def api_portal_data(request: Request) -> dict[str, Any]:
    _check_token(request)
    return portal_store.get_portal_data()


@app.post("/api/portal/prospect")
async def api_portal_add_prospect(request: Request):
    _check_token(request)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "JSON inválido"}, status_code=400)
    try:
        p = portal_store.add_prospect(
            name=body.get("name", ""),
            company=body.get("company", ""),
            role=body.get("role", ""),
            notes=body.get("notes", ""),
            value=body.get("value", 0),
        )
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return {"ok": True, "prospect": p}


@app.post("/api/portal/prospect/{prospect_id}")
async def api_portal_update_prospect(prospect_id: str, request: Request):
    _check_token(request)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "JSON inválido"}, status_code=400)
    try:
        p = portal_store.update_prospect(
            prospect_id,
            status=body.get("status"),
            notes=body.get("notes"),
            value=body.get("value"),
        )
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    if p is None:
        return JSONResponse({"error": "prospecto no encontrado"}, status_code=404)
    return {"ok": True, "prospect": p}


@app.delete("/api/portal/prospect/{prospect_id}")
async def api_portal_delete_prospect(prospect_id: str, request: Request):
    _check_token(request)
    ok = portal_store.delete_prospect(prospect_id)
    if not ok:
        return JSONResponse({"error": "prospecto no encontrado"}, status_code=404)
    return {"ok": True}


@app.post("/api/portal/prospect/{prospect_id}/messages")
async def api_portal_generate_messages(prospect_id: str, request: Request):
    """Generate (or regenerate) the 3 outreach messages for a stored prospect."""
    _check_token(request)
    prospect = portal_store.get_prospect(prospect_id)
    if prospect is None:
        return JSONResponse({"error": "prospecto no encontrado"}, status_code=404)

    from actions.message_generator import generate_messages
    # generate_messages calls the Gemini API (blocking) → run off the event loop.
    result = await _asyncio.get_event_loop().run_in_executor(
        None,
        lambda: generate_messages(
            name=prospect.get("name", ""),
            company=prospect.get("company", ""),
            role=prospect.get("role", ""),
            extra_context=prospect.get("notes", ""),
        ),
    )
    if not result.get("ok"):
        return JSONResponse({"error": result.get("error", "fallo desconocido")}, status_code=502)

    portal_store.set_prospect_messages(prospect_id, result["messages"])
    return {"ok": True, "messages": result["messages"]}


@app.post("/api/portal/ritual/bump")
async def api_portal_ritual_bump(request: Request):
    _check_token(request)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "JSON inválido"}, status_code=400)
    key = body.get("key", "")
    delta = int(body.get("delta", 1))
    try:
        day = portal_store.bump_ritual(key, delta)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return {"ok": True, "ritual": day}


@app.get("/api/portal/actions")
async def api_portal_actions(request: Request) -> dict[str, Any]:
    """Today's proactive action list computed from portal state."""
    _check_token(request)
    return portal_store.compute_actions()


@app.get("/api/portal/sales")
async def api_portal_sales(request: Request) -> dict[str, Any]:
    """Sales module: closed value, pipeline, conversion rates."""
    _check_token(request)
    return portal_store.compute_sales()


# ----- Plantillas de mensajes -----
@app.get("/api/portal/templates")
async def api_portal_templates(request: Request) -> dict[str, Any]:
    _check_token(request)
    from web import templates_store
    return templates_store.list_templates()


@app.post("/api/portal/template")
async def api_portal_add_template(request: Request):
    _check_token(request)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "JSON inválido"}, status_code=400)
    from web import templates_store
    try:
        t = templates_store.add_template(
            category=body.get("category", "otro"),
            name=body.get("name", ""),
            body=body.get("body", ""),
        )
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return {"ok": True, "template": t}


@app.post("/api/portal/template/{template_id}")
async def api_portal_update_template(template_id: str, request: Request):
    _check_token(request)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "JSON inválido"}, status_code=400)
    from web import templates_store
    t = templates_store.update_template(
        template_id,
        category=body.get("category"),
        name=body.get("name"),
        body=body.get("body"),
    )
    if t is None:
        return JSONResponse({"error": "plantilla no encontrada"}, status_code=404)
    return {"ok": True, "template": t}


@app.delete("/api/portal/template/{template_id}")
async def api_portal_delete_template(template_id: str, request: Request):
    _check_token(request)
    from web import templates_store
    if not templates_store.delete_template(template_id):
        return JSONResponse({"error": "plantilla no encontrada"}, status_code=404)
    return {"ok": True}


@app.get("/api/portal/posts")
async def api_portal_posts(request: Request) -> dict[str, Any]:
    """Cola de posts de redes (publicación automática en LinkedIn)."""
    _check_token(request)
    from web import bytenova_posts
    return bytenova_posts.get_queue()


@app.post("/api/portal/posts/{post_id}")
async def api_portal_update_post(post_id: str, request: Request):
    _check_token(request)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "JSON inválido"}, status_code=400)
    from web import bytenova_posts
    try:
        p = bytenova_posts.update_text(post_id, body.get("text", ""))
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    if p is None:
        return JSONResponse({"error": "post no encontrado"}, status_code=404)
    return {"ok": True, "post": p}


@app.get("/api/portal/precios")
async def api_portal_precios(request: Request):
    """Listado de precios interno de ByteNova. Privado: vive en config/
    (fuera de git) y el portal ya exige token."""
    _check_token(request)
    path = BASE_DIR / "config" / "bytenova_precios.json"
    if not path.exists():
        return {"moneda": "COP", "nota": "", "servicios": []}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return JSONResponse({"error": f"No pude leer los precios: {exc}"},
                            status_code=500)


@app.get("/api/portal/inbox")
async def api_portal_inbox(request: Request):
    """Recent ByteNova Gmail inbox, classified (Calendly bookings highlighted)."""
    _check_token(request)
    from actions.gmail_inbox import get_inbox
    # Gmail API calls are blocking → run off the event loop.
    result = await _asyncio.get_event_loop().run_in_executor(None, get_inbox)
    if not result.get("ok"):
        return JSONResponse({"error": result.get("error", "fallo desconocido")}, status_code=502)
    return result


@app.get("/api/portal/filters")
async def api_portal_get_filters(request: Request):
    _check_token(request)
    from actions.inbox_filters import load_filters
    return load_filters()


@app.post("/api/portal/filters")
async def api_portal_save_filters(request: Request):
    _check_token(request)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "JSON inválido"}, status_code=400)
    from actions.inbox_filters import save_filters
    saved = save_filters(body)
    return {"ok": True, "filters": saved}


_PORTAL_FILE     = BASE_DIR / "web" / "portal.html"
_ONEPAGER_FILE   = BASE_DIR / "web" / "servicios_onepager.html"


def _render_onepager(fmt: str) -> bytes:
    """Render the Servicios one-pager to PDF or PNG via Playwright.
    Runs synchronously — call it from a thread/executor, never the event loop."""
    from playwright.sync_api import sync_playwright

    src = _ONEPAGER_FILE.resolve().as_uri()
    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 820, "height": 1200})
            page.goto(src)
            page.wait_for_timeout(600)  # let gradients/fonts settle
            if fmt == "png":
                return page.screenshot(full_page=True)
            return page.pdf(
                format="A4", print_background=True,
                margin={"top": "0", "bottom": "0", "left": "0", "right": "0"},
            )
        finally:
            browser.close()


_SOCIAL_FILE = BASE_DIR / "web" / "social_cards.html"


def _render_social_card(n: int) -> bytes:
    """Render social card #n (1-8) from social_cards.html to a PNG.
    Synchronous — call from a thread/executor."""
    from playwright.sync_api import sync_playwright

    src = _SOCIAL_FILE.resolve().as_uri()
    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 1080, "height": 1080})
            page.goto(src)
            page.wait_for_timeout(600)
            el = page.query_selector(f"#card{n}")
            if el is None:
                raise ValueError(f"card{n} no existe")
            return el.screenshot()
        finally:
            browser.close()


@app.get("/api/portal/social/{card}")
async def api_portal_social(card: int, request: Request):
    """Download a ByteNova social card (1-8) as PNG."""
    _check_token(request)
    if card < 1 or card > 8:
        return JSONResponse({"error": "card debe ser 1-8"}, status_code=400)
    try:
        data = await _asyncio.get_event_loop().run_in_executor(
            None, lambda: _render_social_card(card)
        )
    except Exception as exc:
        return JSONResponse({"error": f"No se pudo generar la tarjeta: {exc!r}"},
                            status_code=500)
    return Response(
        content=data,
        media_type="image/png",
        headers={
            "Content-Disposition": f'attachment; filename="bytenova-card{card}.png"',
            "Cache-Control": "no-store",
        },
    )


@app.get("/api/portal/onepager")
async def api_portal_onepager(request: Request, format: str = "pdf"):
    """Download the Servicios one-pager. ?format=pdf (default) or png."""
    _check_token(request)
    fmt = "png" if format == "png" else "pdf"
    try:
        data = await _asyncio.get_event_loop().run_in_executor(
            None, lambda: _render_onepager(fmt)
        )
    except Exception as exc:
        return JSONResponse({"error": f"No se pudo generar el documento: {exc!r}"},
                            status_code=500)
    media = "image/png" if fmt == "png" else "application/pdf"
    return Response(
        content=data,
        media_type=media,
        headers={
            "Content-Disposition": f'attachment; filename="ByteNova-Servicios.{fmt}"',
            "Cache-Control": "no-store",
        },
    )


# ══════════════════════════════════════════════════════════════════════
#  SYSTEM HEALTH — autodiagnóstico de Nova
# ══════════════════════════════════════════════════════════════════════
#
# La página se pinta en el cliente desde /api/health. Se hace así y no con
# una plantilla en el servidor porque medir cuesta ~1 s: servir el HTML al
# instante y rellenarlo después hace que la página abra ya, en vez de
# quedarse en blanco mientras corren veintitrés sondas.


@app.get("/api/health")
async def api_health(request: Request) -> dict[str, Any]:
    """Estado completo del self-healing."""
    _check_token(request)
    try:
        from nova.healing import get_healing
        healing = get_healing()
        healing.health()          # mide fresco
        healing.diagnosticar(auditar=False)
        return healing.estado()
    except Exception as exc:
        return {"activo": False, "error": f"{exc.__class__.__name__}: {exc}"}


@app.post("/api/health/repair")
async def api_health_repair(request: Request) -> dict[str, Any]:
    """Lanza una reparación. Siempre con confirmación explícita en el cuerpo.

    Nunca repara por el hecho de que llamen al endpoint: el dashboard es una
    superficie de red, y una reparación disparada por una petición suelta es
    justo lo que el §16 no quiere. `confirmado` tiene que venir en el JSON.
    """
    _check_token(request)
    try:
        cuerpo = await request.json()
    except Exception:
        cuerpo = {}
    if not cuerpo.get("confirmado"):
        raise HTTPException(status_code=400,
                            detail="falta 'confirmado': true en el cuerpo")
    try:
        from nova.healing import get_healing
        r = get_healing().reparar(str(cuerpo.get("firma") or ""),
                                  confirmado=True,
                                  dry_run=bool(cuerpo.get("seco")))
        return r.to_dict()
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


_HEALTH_HTML = """<!doctype html><html lang="es"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Nova · System Health</title><style>
:root{--bg:#0b1020;--card:#141a2e;--fg:#e6ecff;--dim:#8a96b8;--line:#232b45;
--ok:#37d67a;--warn:#f5a623;--crit:#f2536d;--unk:#5a6a90}
*{box-sizing:border-box}body{margin:0;font:15px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;
background:var(--bg);color:var(--fg);padding:24px}
h1{font-size:20px;margin:0 0 4px}.sub{color:var(--dim);font-size:13px;margin-bottom:20px}
.grid{display:grid;gap:14px;grid-template-columns:repeat(auto-fit,minmax(240px,1fr))}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:16px}
.card h2{font-size:12px;text-transform:uppercase;letter-spacing:.08em;color:var(--dim);margin:0 0 10px}
.score{font-size:44px;font-weight:700;line-height:1}
.badge{display:inline-block;padding:3px 10px;border-radius:999px;font-size:12px;font-weight:600}
.HEALTHY{background:rgba(55,214,122,.15);color:var(--ok)}
.DEGRADED{background:rgba(245,166,35,.15);color:var(--warn)}
.WARNING{background:rgba(245,166,35,.2);color:var(--warn)}
.CRITICAL{background:rgba(242,83,109,.18);color:var(--crit)}
table{width:100%;border-collapse:collapse}td{padding:5px 0;border-bottom:1px solid var(--line);font-size:13px}
td:last-child{text-align:right;color:var(--dim)}tr:last-child td{border-bottom:0}
.dot{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:8px}
.d-OK{background:var(--ok)}.d-WARNING{background:var(--warn)}
.d-CRITICAL{background:var(--crit)}.d-UNKNOWN{background:#5a6a90}
.prob{border-left:3px solid var(--warn);padding:8px 12px;margin:8px 0;background:rgba(245,166,35,.06);border-radius:0 8px 8px 0}
.prob b{display:block;font-size:13px}.prob span{font-size:12px;color:var(--dim)}
.err{color:var(--crit)}.mono{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12px}
</style></head><body>
<h1>Nova · System Health</h1>
<div class="sub" id="sub">midiendo…</div>
<div class="grid" id="grid"></div>
<script>
const token = new URLSearchParams(location.search).get('token') || '';
const E = (t,c,h)=>{const e=document.createElement(t); if(c)e.className=c; if(h!==undefined)e.innerHTML=h; return e;};
function card(t,body){const c=E('div','card'); c.appendChild(E('h2',null,t)); c.appendChild(body); return c;}
function tabla(filas){const t=E('table');
  filas.forEach(([a,b,estado])=>{const tr=E('tr');
    const d = estado?`<span class="dot d-${estado}"></span>`:'';
    tr.appendChild(E('td',null,d+a)); tr.appendChild(E('td',null,b??'')); t.appendChild(tr);});
  return t;}
async function cargar(){
  let d;
  try{ const r = await fetch('/api/health?token='+encodeURIComponent(token));
       if(!r.ok) throw new Error('HTTP '+r.status); d = await r.json(); }
  catch(e){ document.getElementById('sub').innerHTML='<span class="err">No pude leer el estado: '+e.message+'</span>'; return; }
  const g = document.getElementById('grid'); g.innerHTML='';
  if(d.error){ document.getElementById('sub').innerHTML='<span class="err">'+d.error+'</span>'; return; }
  const inf = (d.monitor && d.monitor.informe) || {};
  const checks = inf.checks || [];
  document.getElementById('sub').textContent =
    checks.length+' sondas · tendencia '+(d.monitor?d.monitor.tendencia:'?')+
    ' · '+(d.auto_repair?('reparación automática hasta '+d.max_riesgo):'solo diagnóstico');

  const s=E('div'); s.appendChild(E('div','score',(d.score??'—')+'%'));
  s.appendChild(E('div','badge '+(d.estado||''),d.estado||'sin medir'));
  g.appendChild(card('Health Score',s));

  const areas={}; checks.forEach(c=>{ (areas[c.area]=areas[c.area]||[]).push(c); });
  const orden={CRITICAL:0,WARNING:1,UNKNOWN:2,OK:3};
  Object.keys(areas).sort().forEach(a=>{
    const filas = areas[a].sort((x,y)=>orden[x.estado]-orden[y.estado])
      .map(c=>[c.name, c.detalle, c.estado]);
    g.appendChild(card(a, tabla(filas)));
  });

  const box=E('div');
  const diags=(d.diagnosticos||[]).filter(x=>!x.benigno);
  if(!diags.length) box.appendChild(E('div',null,'<span class="dot d-OK"></span>Sin problemas confirmados.'));
  diags.forEach(x=>{const p=E('div','prob');
    p.appendChild(E('b',null,x.problema));
    p.appendChild(E('span',null,x.causa+'<br>reparación: <span class="mono">'+
      (x.reparacion||'manual')+'</span> · riesgo '+x.riesgo+' · confianza '+
      Math.round((x.confianza||0)*100)+'%'));
    box.appendChild(p);});
  g.appendChild(card('Último diagnóstico',box));

  const a=d.auditoria||{}, l=d.ledger||{}, b=d.breaker||{};
  g.appendChild(card('Reparaciones', tabla([
    ['exitosas', a.exitosas??0],['fallidas', a.fallidas??0],
    ['rollbacks', a.rollbacks??0],['incidentes', l.incidentes??0],
    ['abiertos', (l.incidentes??0)-(l.resueltos??0)],
    ['circuit breaker', b.abierto?'ABIERTO':'cerrado', b.abierto?'CRITICAL':'OK'],
  ])));
  if(b.abierto) g.appendChild(card('Self-healing detenido',
    E('div','prob','<b>SELF_HEALING_DISABLED</b><span>'+(b.motivo||'')+'</span>')));
  const bk=d.backups||{};
  g.appendChild(card('Backups', tabla(
    [['snapshots', bk.total??0]].concat((bk.ultimos||[]).slice(0,4)
      .map(x=>[x.id, x.reparacion||'—'])))));
}
cargar(); setInterval(cargar, 60000);
</script></body></html>"""


@app.get("/health", response_class=HTMLResponse)
async def health_page(request: Request) -> HTMLResponse:
    if request.query_params.get("token") != TOKEN:
        return HTMLResponse(
            content=("<html><body style='font-family:sans-serif;"
                     "background:#0b1020;color:#e6ecff;padding:32px;'>"
                     "<h2>Nova · System Health</h2><p>Token inválido.</p>"
                     "</body></html>"),
            status_code=401)
    return HTMLResponse(content=_HEALTH_HTML)


@app.get("/portal", response_class=HTMLResponse)
async def portal(request: Request) -> HTMLResponse:
    if request.query_params.get("token") != TOKEN:
        return HTMLResponse(
            content=(
                "<html><body style='font-family:sans-serif;background:#0b1020;"
                "color:#e6ecff;padding:32px;'><h2>ByteNova · Portal</h2>"
                "<p>Token inválido.</p></body></html>"
            ),
            status_code=401,
        )
    # Served fresh from disk each request → edits don't need a JARVIS restart.
    try:
        return HTMLResponse(content=_PORTAL_FILE.read_text(encoding="utf-8"))
    except Exception as exc:
        return HTMLResponse(
            content=f"<h2>Error cargando el portal</h2><pre>{exc}</pre>",
            status_code=500,
        )


@app.get("/", response_class=HTMLResponse)
async def index(request: Request) -> HTMLResponse:
    qp = request.query_params.get("token")
    if qp != TOKEN:
        # Don't reveal the proper token. Show a tiny page so the señor knows
        # he hit the right host but needs the token.
        return HTMLResponse(
            content=(
                "<html><body style='font-family:sans-serif;background:#0b1020;"
                "color:#e6ecff;padding:32px;'>"
                "<h2>JARVIS Dashboard</h2>"
                "<p>Acceso denegado. Falta o es inválido el token.</p>"
                "<p>El token está en <code>config/dashboard_token.json</code>"
                " en tu PC.</p></body></html>"
            ),
            status_code=401,
        )
    return HTMLResponse(content=_DASHBOARD_HTML)


@app.get("/api/healthz")
async def healthz() -> dict[str, str]:
    """Unauthenticated cheap healthcheck — useful for Tailscale connectivity probing."""
    return {"status": "ok"}


# ---------------------------------------------------------------------------
# Phone push-to-talk bridge
# ---------------------------------------------------------------------------
# Accepts raw 16-bit PCM 16 kHz mono audio in the request body. Injects it
# into the live JARVIS session and collects JARVIS's response audio (24 kHz
# PCM 16-bit mono) for a short window, returning it as the response body.
#
# Caller (phone JS) is expected to:
#   1. Capture mic via AudioContext at 16 kHz
#   2. Convert Float32 → Int16
#   3. POST the binary blob to /api/speak?token=…
#   4. Receive binary 24 kHz PCM and play via AudioContext

import asyncio as _asyncio
from fastapi import Response

# How long to wait for JARVIS to respond after we feed it audio.
# Long bursts (~6 s) need real-time-paced upload to Gemini plus VAD silence
# plus generation time, so 15 s was occasionally tight. 30 s is generous.
_RESPONSE_TOTAL_TIMEOUT = 30.0  # max total seconds we hold the HTTP request
_RESPONSE_QUIET_TIMEOUT = 1.5   # if no chunk arrives in this many seconds, end


async def _collect_response_audio(jarvis) -> bytes:
    """Subscribe to JARVIS's response stream, accumulate chunks until the
    response goes quiet (~1.5 s without chunks) or total timeout."""
    q = jarvis.subscribe_response_audio()
    parts: list[bytes] = []
    deadline = _asyncio.get_event_loop().time() + _RESPONSE_TOTAL_TIMEOUT
    try:
        while True:
            now = _asyncio.get_event_loop().time()
            timeout = min(_RESPONSE_QUIET_TIMEOUT, max(0.05, deadline - now))
            try:
                chunk = await _asyncio.wait_for(q.get(), timeout=timeout)
                parts.append(chunk)
            except _asyncio.TimeoutError:
                if parts:
                    break
                if _asyncio.get_event_loop().time() >= deadline:
                    break
                continue
    finally:
        jarvis.unsubscribe_response_audio(q)
    return b"".join(parts)


@app.post("/api/speak")
async def api_speak(request: Request) -> Response:
    _check_token(request)

    # Use the shared singleton module — NOT `from main import …` which would
    # see a different module copy than the running __main__ script.
    from actions.jarvis_state import get_instance
    jarvis = get_instance()
    if jarvis is None or jarvis.session is None or jarvis._loop is None:
        return JSONResponse(
            {"error": "JARVIS no está conectado. Despiértalo primero."},
            status_code=503,
        )

    body = await request.body()
    if not body:
        return JSONResponse({"error": "empty body"}, status_code=400)

    jarvis.remote_session_active.set()
    try:
        ok = jarvis.ingest_remote_audio_burst(body)
        if not ok:
            return JSONResponse({"error": "no se pudo inyectar el audio"}, status_code=503)
        pcm = await _collect_response_audio(jarvis)
    finally:
        jarvis.remote_session_active.clear()

    return Response(
        content=pcm,
        media_type="audio/pcm",
        headers={
            "X-Sample-Rate": "24000",
            "X-Channels": "1",
            "X-Bytes-Per-Sample": "2",
            "Cache-Control": "no-store",
        },
    )


# ---------------------------------------------------------------------------
# Server lifecycle
# ---------------------------------------------------------------------------
def start_dashboard_in_background(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> tuple[str, str, int, str]:
    """Spawn the FastAPI server in a daemon thread.
    Returns (scheme, host, port, token).
    Auto-detects TLS: if config/tls.crt and config/tls.key exist, serves HTTPS.
    Browsers require HTTPS for getUserMedia(), so the phone PTT page only
    works when these certs are present."""
    import uvicorn

    cert_path = BASE_DIR / "config" / "tls.crt"
    key_path  = BASE_DIR / "config" / "tls.key"

    cfg_kwargs: dict[str, Any] = dict(
        app=app,
        host=host,
        port=port,
        log_level="warning",
        access_log=False,
        loop="asyncio",
    )

    scheme = "http"
    if cert_path.exists() and key_path.exists():
        cfg_kwargs["ssl_certfile"] = str(cert_path)
        cfg_kwargs["ssl_keyfile"]  = str(key_path)
        scheme = "https"
        logger.info("Dashboard TLS enabled (cert=%s)", cert_path)
    else:
        logger.warning("Dashboard running in HTTP mode — phone mic will be blocked by browsers.")

    cfg = uvicorn.Config(**cfg_kwargs)
    server = uvicorn.Server(cfg)

    def _run():
        try:
            import asyncio
            asyncio.run(server.serve())
        except Exception as exc:
            logger.exception("Dashboard server crashed: %s", exc)

    t = threading.Thread(target=_run, daemon=True, name="jarvis-dashboard")
    t.start()
    return scheme, host, port, TOKEN


if __name__ == "__main__":
    # Run standalone for local development:
    #   python -m web.dashboard
    import uvicorn
    print(f"Token: {TOKEN}")
    print(f"Open: http://localhost:{DEFAULT_PORT}/?token={TOKEN}")
    uvicorn.run(app, host=DEFAULT_HOST, port=DEFAULT_PORT, log_level="info")
