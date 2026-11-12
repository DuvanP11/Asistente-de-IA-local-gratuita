#!/usr/bin/env bash
#
# Instala los backends del módulo Designer de Nova.
#
# Lo que NO hace, y es deliberado: tocar el entorno de Nova. Todo lo pesado
# —torch, diffusers, TripoSR— va a ~/.nova-designer, en un intérprete propio.
# El venv de Nova sigue siendo el que era; si mañana borras ~/.nova-designer,
# Nova arranca igual y solo pierde el diseño 3D.
#
# Es idempotente: puedes ejecutarlo varias veces y solo hace lo que falte.
#
#   ./scripts/install_designer.sh              # todo
#   ./scripts/install_designer.sh --sin-modelo # sin el checkpoint de 4 GB
#

set -euo pipefail

VERDE='\033[0;32m'; AMARILLO='\033[1;33m'; ROJO='\033[0;31m'
AZUL='\033[0;34m'; GRIS='\033[0;90m'; NC='\033[0m'

BASE="$HOME/.nova-designer"
VENV="$BASE/designer-venv"
PY_VERSION="3.11.15"
PY_RELEASE="20260728"
DESCARGAR_MODELO=1

for arg in "$@"; do
  case "$arg" in
    --sin-modelo) DESCARGAR_MODELO=0 ;;
    -h|--help) sed -n '2,20p' "$0"; exit 0 ;;
  esac
done

paso()  { echo -e "\n${AZUL}▸ $1${NC}"; }
ok()    { echo -e "  ${VERDE}✓${NC} $1"; }
aviso() { echo -e "  ${AMARILLO}!${NC} $1"; }
error() { echo -e "  ${ROJO}✗${NC} $1"; }

echo -e "${AZUL}══════════════════════════════════════════════════════════${NC}"
echo -e "${AZUL}  NOVA DESIGNER — instalación de backends${NC}"
echo -e "${AZUL}══════════════════════════════════════════════════════════${NC}"
echo -e "${GRIS}  Todo va a $BASE (fuera del proyecto)${NC}"

mkdir -p "$BASE"

# ── Arquitectura ──────────────────────────────────────────────────────
ARCH="$(uname -m)"
case "$ARCH" in
  arm64)  PY_ARCH="aarch64-apple-darwin" ;;
  x86_64) PY_ARCH="x86_64-apple-darwin" ;;
  *) error "arquitectura no soportada: $ARCH"; exit 1 ;;
esac
paso "Equipo"
ok "macOS $ARCH"

# ── 1. Intérprete propio ──────────────────────────────────────────────
# Python 3.11 y no el del sistema: torch y TripoSR tienen ruedas para él, y
# así el Designer no depende de qué Python tenga instalado el usuario.
paso "1/5 · Python 3.11 aparte"
if [ -x "$BASE/python311/bin/python3" ]; then
  ok "ya estaba ($($BASE/python311/bin/python3 --version))"
else
  URL="https://github.com/astral-sh/python-build-standalone/releases/download/${PY_RELEASE}/cpython-${PY_VERSION}%2B${PY_RELEASE}-${PY_ARCH}-install_only.tar.gz"
  echo -e "${GRIS}  descargando…${NC}"
  curl -sSL --fail-with-body -o "$BASE/py.tar.gz" "$URL"
  tar xzf "$BASE/py.tar.gz" -C "$BASE"
  mv "$BASE/python" "$BASE/python311"
  rm -f "$BASE/py.tar.gz"
  ok "instalado ($($BASE/python311/bin/python3 --version))"
fi

# ── 2. Entorno con torch ──────────────────────────────────────────────
paso "2/5 · Entorno del Designer (torch, diffusers, TripoSR)"
if [ ! -d "$VENV" ]; then
  "$BASE/python311/bin/python3" -m venv "$VENV"
  ok "entorno creado"
fi

# `python -m pip` y no el script `pip`: si alguna vez se mueve la carpeta, el
# shebang de los scripts del venv apunta a una ruta que ya no existe.
PIP="$VENV/bin/python -m pip"
$PIP install -q --upgrade pip setuptools wheel

echo -e "${GRIS}  torch (esto tarda, son ~2 GB)…${NC}"
$PIP install -q torch torchvision

echo -e "${GRIS}  diffusers y compañía…${NC}"
# transformers < 5 a propósito: la 5.x renombró las capas internas del ViT y
# los pesos de TripoSR ya no cargan («Missing key(s) in state_dict»).
$PIP install -q diffusers "transformers<5" accelerate safetensors omegaconf \
                fastapi uvicorn pillow numpy einops trimesh rembg onnxruntime \
                huggingface-hub "imageio[ffmpeg]" xatlas moderngl

echo -e "${GRIS}  torchmcubes (compila, necesita Xcode CLT)…${NC}"
if $VENV/bin/python -c "import torchmcubes" 2>/dev/null; then
  ok "torchmcubes ya estaba"
elif $PIP install -q "git+https://github.com/tatsy/torchmcubes.git" 2>/dev/null; then
  ok "torchmcubes compilado"
else
  aviso "torchmcubes no compiló — instala las Command Line Tools:"
  aviso "  xcode-select --install"
fi

DISPOSITIVO=$($VENV/bin/python -c "import torch; print('MPS' if torch.backends.mps.is_available() else 'CPU')" 2>/dev/null || echo "?")
ok "torch listo — acelera por $DISPOSITIVO"

# ── 3. TripoSR ────────────────────────────────────────────────────────
paso "3/5 · TripoSR"
if [ -f "$BASE/triposr/run.py" ]; then
  ok "ya estaba"
else
  git clone --depth 1 https://github.com/VAST-AI-Research/TripoSR.git "$BASE/triposr" 2>&1 | tail -1
  ok "clonado"
fi
echo -e "${GRIS}  (los pesos, ~1,7 GB, se descargan solos en la primera conversión)${NC}"

# ── 4. Checkpoint de Stable Diffusion ─────────────────────────────────
paso "4/5 · Modelo de imágenes"
mkdir -p "$BASE/models"
MODELO="$BASE/models/v1-5-pruned-emaonly.safetensors"
if [ -f "$MODELO" ]; then
  ok "ya estaba ($(du -h "$MODELO" | cut -f1))"
elif [ "$DESCARGAR_MODELO" = "0" ]; then
  aviso "omitido por --sin-modelo"
else
  echo -e "${GRIS}  descargando SD 1.5 (~4 GB)…${NC}"
  curl -sSL --fail-with-body -o "$MODELO" \
    "https://huggingface.co/stable-diffusion-v1-5/stable-diffusion-v1-5/resolve/main/v1-5-pruned-emaonly.safetensors?download=true"
  ok "descargado ($(du -h "$MODELO" | cut -f1))"
fi

# ── 5. Blender y Three.js ─────────────────────────────────────────────
paso "5/5 · Blender y visor"
if [ -x "/Applications/Blender.app/Contents/MacOS/Blender" ]; then
  ok "Blender $(/Applications/Blender.app/Contents/MacOS/Blender --version 2>/dev/null | head -1 | cut -d' ' -f2)"
elif command -v blender >/dev/null 2>&1; then
  ok "Blender en el PATH"
else
  aviso "Blender no está instalado — descárgalo de https://www.blender.org/download/"
  aviso "  (o pon la ruta en BLENDER_PATH dentro de .env)"
fi

# Three.js en local, nunca desde un CDN: el visor tiene que abrir sin red.
mkdir -p "$BASE/web"
if [ -f "$BASE/web/three.min.js" ]; then
  ok "Three.js ya estaba"
else
  if curl -sSL --fail -o "$BASE/web/three.min.js" \
      "https://unpkg.com/three@0.128.0/build/three.min.js" 2>/dev/null && \
     curl -sSL --fail -o "$BASE/web/GLTFLoader.js" \
      "https://unpkg.com/three@0.128.0/examples/js/loaders/GLTFLoader.js" 2>/dev/null; then
    cat "$BASE/web/GLTFLoader.js" >> "$BASE/web/three.min.js"
    rm -f "$BASE/web/GLTFLoader.js"
    ok "Three.js descargado (visor offline)"
  else
    aviso "no pude descargar Three.js; el visor WebGL quedará desactivado"
  fi
fi

echo
echo -e "${VERDE}══════════════════════════════════════════════════════════${NC}"
echo -e "${VERDE}  Listo${NC}"
echo -e "${VERDE}══════════════════════════════════════════════════════════${NC}"
echo -e "  Copia la configuración si aún no lo has hecho:"
echo -e "    ${GRIS}grep -A99 'DISEÑO 3D' .env.example >> .env${NC}"
echo -e "  Comprueba el estado:"
echo -e "    ${GRIS}./start_designer.sh --doctor${NC}"
echo
