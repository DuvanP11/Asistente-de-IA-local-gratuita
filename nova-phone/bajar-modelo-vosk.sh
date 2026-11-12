#!/bin/zsh
# Baja el modelo de voz en español que la app usa para oír "nova" sin internet
# (Vosk, modelo pequeño, ~39 MB) y lo deja donde Gradle lo empaqueta.
# No va en el repositorio por su tamaño (58 MB descomprimido).
set -e
AQUI="$(cd "$(dirname "$0")" && pwd)"
DESTINO="$AQUI/app/src/main/assets/model-es"
URL="https://alphacephei.com/vosk/models/vosk-model-small-es-0.42.zip"

if [[ -f "$DESTINO/am/final.mdl" ]]; then
  echo "El modelo ya está en $DESTINO"
  exit 0
fi

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
echo "Bajando el modelo de voz (~39 MB)…"
curl -fL --progress-bar -o "$TMP/modelo.zip" "$URL"
unzip -q "$TMP/modelo.zip" -d "$TMP"
mkdir -p "$DESTINO"
rsync -a "$TMP/vosk-model-small-es-0.42/" "$DESTINO/"
# Vosk para Android exige un archivo `uuid` junto al modelo: con él sabe si debe
# volver a descomprimirlo cuando cambia.
uuidgen | tr 'A-Z' 'a-z' > "$DESTINO/uuid"
echo "Listo: $DESTINO"
