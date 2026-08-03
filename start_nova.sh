#!/usr/bin/env bash
# ══════════════════════════════════════════════════════════════════════
#  NOVA — arranque único (macOS / Linux)
#
#      ./start_nova.sh              arranca Nova
#      ./start_nova.sh --check      solo diagnostica, no arranca
#      ./start_nova.sh --setup      instala dependencias y sale
#      ./start_nova.sh --test       ejecuta los tests
#
#  El script comprueba el entorno y AVISA de lo que falta, pero no se
#  planta por ello: Nova está hecha para funcionar en modo reducido.
# ══════════════════════════════════════════════════════════════════════

set -uo pipefail          # sin -e: un chequeo fallido no debe abortar

cd "$(dirname "${BASH_SOURCE[0]}")" || exit 1
BASE_DIR="$(pwd)"

VERDE='\033[0;32m'; AMARILLO='\033[1;33m'; ROJO='\033[0;31m'
AZUL='\033[0;34m';  GRIS='\033[0;90m';     NC='\033[0m'

ok()    { echo -e "  ${VERDE}✓${NC} $1"; }
avisa() { echo -e "  ${AMARILLO}!${NC} $1"; }
error() { echo -e "  ${ROJO}✗${NC} $1"; }
info()  { echo -e "  ${GRIS}·${NC} $1"; }

echo -e "${AZUL}"
echo "  ╔═══════════════════════════════════════════════╗"
echo "  ║   N O V A   —   asistente local               ║"
echo "  ╚═══════════════════════════════════════════════╝"
echo -e "${NC}"

MODO="${1:-run}"

# ── 1. Python ─────────────────────────────────────────────────────────
echo "▸ Entorno de Python"

if [ -x ".venv/bin/python" ]; then
    PYTHON=".venv/bin/python"
    ok "entorno virtual .venv"
elif [ -x "venv/bin/python" ]; then
    PYTHON="venv/bin/python"
    ok "entorno virtual venv"
elif [ "$MODO" = "--setup" ]; then
    # En una máquina nueva no hay entorno todavía: se crea aquí, porque
    # instalar las dependencias en el Python del sistema es la forma más
    # rápida de romper otra cosa que ya estuviera instalada.
    SYS_PYTHON="$(command -v python3 || command -v python)"
    if [ -z "$SYS_PYTHON" ]; then
        error "no hay Python instalado. Instálalo desde https://python.org"
        exit 1
    fi
    info "creando entorno virtual .venv…"
    "$SYS_PYTHON" -m venv .venv || {
        error "no pude crear el entorno virtual"; exit 1; }
    PYTHON=".venv/bin/python"
    ok "entorno virtual .venv creado"
else
    PYTHON="$(command -v python3 || command -v python)"
    if [ -z "$PYTHON" ]; then
        error "no hay Python instalado. Instálalo desde https://python.org"
        exit 1
    fi
    avisa "sin entorno virtual — se usará el Python del sistema"
    info  "crear uno:  ./start_nova.sh --setup"
fi

PY_VER="$($PYTHON -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")' 2>/dev/null)"
info "Python $PY_VER  ($PYTHON)"

if ! $PYTHON -c 'import sys; sys.exit(0 if sys.version_info >= (3,11) else 1)' 2>/dev/null; then
    error "Nova necesita Python 3.11 o superior (tienes $PY_VER)"
    exit 1
fi

# ── 2. Instalación de dependencias ────────────────────────────────────
if [ "$MODO" = "--setup" ]; then
    echo
    echo "▸ Instalando dependencias de Python"
    $PYTHON -m pip install --upgrade pip -q
    $PYTHON -m pip install -r requirements.txt || {
        error "falló la instalación de dependencias"; exit 1; }
    ok "paquetes de Python instalados"

    $PYTHON -m playwright install chromium >/dev/null 2>&1 \
        && ok "Chromium para Playwright" \
        || avisa "no pude instalar Chromium (el navegador quedará desactivado)"

    echo
    echo "▸ Configuración"
    if [ ! -f ".env" ] && [ -f ".env.example" ]; then
        cp .env.example .env && ok ".env creado desde la plantilla"
    fi
    mkdir -p data logs workspace browser_profiles data/faces
    ok "carpetas de trabajo creadas"

    # ── Ollama: el cerebro local ──────────────────────────────────────
    echo
    echo "▸ Cerebro local (Ollama)"
    OLLAMA_BIN="$(command -v ollama || true)"
    [ -z "$OLLAMA_BIN" ] && [ -x "/Applications/Ollama.app/Contents/Resources/ollama" ] \
        && OLLAMA_BIN="/Applications/Ollama.app/Contents/Resources/ollama"

    if [ -z "$OLLAMA_BIN" ]; then
        avisa "Ollama no está instalado"
        info  "descárgalo de https://ollama.com/download y luego:"
        info  "    ollama pull qwen3:14b"
        info  "    ollama pull nomic-embed-text"
        info  "Sin Ollama, Nova funciona igual: el texto lo razona Gemini."
    else
        ok "Ollama encontrado"
        curl -sf -m 3 http://localhost:11434/api/version >/dev/null 2>&1 || {
            info "arrancando el servicio…"
            nohup "$OLLAMA_BIN" serve > logs/ollama.log 2>&1 &
            sleep 4
        }
        MODELO="$(grep -E '^OLLAMA_MODEL=' .env 2>/dev/null | cut -d= -f2- | tr -d '\" ')"
        MODELO="${MODELO:-qwen3:14b}"
        if curl -sf -m 5 http://localhost:11434/api/tags 2>/dev/null | grep -q "\"${MODELO%%:*}"; then
            ok "modelo $MODELO ya descargado"
        else
            # ~9 GB no se bajan sin preguntar: puede ser una conexión medida.
            echo
            printf "  ¿Descargo el modelo %s? Son unos 9 GB. [s/N]: " "$MODELO"
            read -r RESPUESTA
            case "$RESPUESTA" in
                s|S|si|Si|SI|sí|y|Y)
                    "$OLLAMA_BIN" pull "$MODELO" && ok "modelo $MODELO listo"
                    "$OLLAMA_BIN" pull nomic-embed-text >/dev/null 2>&1 \
                        && ok "modelo de embeddings listo"
                    ;;
                *)
                    info "saltado. Cuando quieras:  ollama pull $MODELO"
                    ;;
            esac
        fi
    fi

    echo
    echo "▸ Comprobación"
    $PYTHON -m pytest tests/ -q --no-header 2>&1 | tail -1

    echo
    ok "instalación terminada"
    echo
    info "Falta la clave de Gemini (la voz la necesita): Nova te la pedirá"
    info "en una ventana la primera vez que arranques. Se consigue gratis en"
    info "https://aistudio.google.com/apikey"
    echo
    info "Arranca con:  ./start_nova.sh"
    exit 0
fi

if [ "$MODO" = "--test" ]; then
    echo
    echo "▸ Tests"
    exec $PYTHON -m pytest tests/ -v
fi

# ── 3. Dependencias críticas ──────────────────────────────────────────
echo
echo "▸ Dependencias"

FALTAN=""
for modulo in PyQt6 google.genai sounddevice requests; do
    if $PYTHON -c "import $modulo" 2>/dev/null; then
        ok "$modulo"
    else
        error "$modulo NO instalado"
        FALTAN="sí"
    fi
done

if [ -n "$FALTAN" ]; then
    echo
    error "faltan dependencias imprescindibles"
    info  "instálalas con:  ./start_nova.sh --setup"
    exit 1
fi

for modulo in playwright chromadb reportlab matplotlib insightface onnxruntime cv2; do
    if $PYTHON -c "import $modulo" 2>/dev/null; then
        ok "$modulo"
    else
        avisa "$modulo ausente — esa capacidad queda desactivada"
    fi
done

# ── 4. Configuración ──────────────────────────────────────────────────
echo
echo "▸ Configuración"

if [ ! -f ".env" ]; then
    if [ -f ".env.example" ]; then
        cp .env.example .env
        ok ".env creado desde la plantilla"
    else
        avisa "sin .env — se usarán los valores por defecto"
    fi
else
    ok ".env"
fi

if [ -f "config/api_keys.json" ]; then
    if grep -q '"gemini_api_key"\s*:\s*"[^"]\{15,\}"' config/api_keys.json 2>/dev/null; then
        ok "clave de Gemini configurada (necesaria para la voz)"
    else
        avisa "config/api_keys.json existe pero la clave parece vacía"
    fi
else
    avisa "sin clave de Gemini — Nova la pedirá al arrancar"
fi

mkdir -p data logs workspace browser_profiles data/faces
ok "carpetas de trabajo listas"

# ── 4b. Cámara (solo macOS) ───────────────────────────────────────────
if [ "$(uname -s)" = "Darwin" ]; then
    if $PYTHON -c "import cv2" 2>/dev/null; then
        # No se abre la cámara aquí: encenderla para "comprobar" dejaría el
        # indicador verde parpadeando en cada arranque. Solo se avisa.
        info "si la visión no funciona, autoriza la cámara en"
        info "Ajustes → Privacidad y seguridad → Cámara (para tu Terminal)"
    fi
fi

# ── 5. Ollama ─────────────────────────────────────────────────────────
echo
echo "▸ Cerebro local (Ollama)"

OLLAMA_HOST_URL="$(grep -E '^OLLAMA_HOST=' .env 2>/dev/null | cut -d= -f2- | tr -d '"' | tr -d ' ')"
OLLAMA_HOST_URL="${OLLAMA_HOST_URL:-http://localhost:11434}"
OLLAMA_MODELO="$(grep -E '^OLLAMA_MODEL=' .env 2>/dev/null | cut -d= -f2- | tr -d '"' | tr -d ' ')"
OLLAMA_MODELO="${OLLAMA_MODELO:-qwen3:14b}"

OLLAMA_BIN="$(command -v ollama || true)"
if [ -z "$OLLAMA_BIN" ] && [ -x "/Applications/Ollama.app/Contents/Resources/ollama" ]; then
    OLLAMA_BIN="/Applications/Ollama.app/Contents/Resources/ollama"
fi

if curl -sf -m 3 "${OLLAMA_HOST_URL}/api/version" >/dev/null 2>&1; then
    ok "Ollama responde en $OLLAMA_HOST_URL"
    if curl -sf -m 5 "${OLLAMA_HOST_URL}/api/tags" 2>/dev/null | grep -q "\"${OLLAMA_MODELO%%:*}"; then
        ok "modelo $OLLAMA_MODELO disponible"
    else
        avisa "el modelo $OLLAMA_MODELO no está descargado"
        info  "descárgalo con:  ollama pull $OLLAMA_MODELO"
    fi
elif [ -n "$OLLAMA_BIN" ]; then
    avisa "Ollama instalado pero apagado — lo arranco"
    nohup "$OLLAMA_BIN" serve > logs/ollama.log 2>&1 &
    for _ in 1 2 3 4 5 6 7 8 9 10; do
        sleep 1
        if curl -sf -m 2 "${OLLAMA_HOST_URL}/api/version" >/dev/null 2>&1; then
            ok "Ollama arrancado"
            break
        fi
    done
else
    avisa "Ollama no está instalado"
    info  "instálalo desde https://ollama.com/download"
    info  "Nova funcionará igual: el razonamiento de texto irá por Gemini"
fi

# ── 6. Estado de Nova ─────────────────────────────────────────────────
echo
echo "▸ Sistemas de Nova"
$PYTHON - <<'PYCODE' 2>/dev/null || echo "  ! el diagnóstico modular no está disponible"
try:
    from nova import get_nova
    nova = get_nova()
    nova.start(warmup=False)
    estado = nova.status()
    from nova.persistence.db import get_db
    print(f"  ✓ paquete modular v{estado.get('version','?')}")
    print(f"  · memoria: {estado.get('memory',{}).get('backend','?')} "
          f"({estado.get('memory',{}).get('documents',0)} documentos)")
    print(f"  · base de datos: esquema v{get_db().current_version()}")
    print(f"  · razonamiento en texto: {estado.get('llm',{}).get('effective','?')}")

    if nova.settings.enable_vision:
        from nova.vision.engines import engine_status
        motor = engine_status()
        disponibles = [k for k, v in motor.get("available", {}).items() if v]
        acelerador = [p for p in motor.get("providers", [])
                      if p not in ("CPUExecutionProvider", "AzureExecutionProvider")]
        if disponibles:
            gente = nova.vision.list_people()
            print(f"  · visión: {disponibles[0]} (ArcFace) sobre "
                  f"{acelerador[0].replace('ExecutionProvider','') if acelerador else 'CPU'} "
                  f"— {len(gente)} persona(s) registrada(s)")
        else:
            print("  ! visión sin motor: pip install insightface onnxruntime")

    if nova.settings.enable_api:
        from nova.api.server import api_status
        api = api_status()
        print(f"  · API local: http://{api['host']}:{api['port']} "
              f"({'escuchando' if api['running'] else 'se abrirá al arrancar'})")

    recuperable = nova.check_recovery()
    if recuperable:
        print(f"  ! hay una sesión anterior sin terminar — Nova preguntará si la retomas")
except Exception as exc:
    print(f"  ! paquete modular no disponible: {exc!r}")
    print(f"  · Nova arrancará en modo clásico")
PYCODE

# ── 7. Arranque ───────────────────────────────────────────────────────
if [ "$MODO" = "--check" ]; then
    echo
    info "solo diagnóstico (--check): no se arranca Nova"
    exit 0
fi

echo
echo -e "${VERDE}▸ Arrancando Nova…${NC}"
echo -e "${GRIS}  Los registros quedan en logs/ · Ctrl-C para salir${NC}"
echo

exec $PYTHON main.py
