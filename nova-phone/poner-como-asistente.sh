#!/bin/zsh
# Pone a Nova como asistente del sistema por cable, para cuando el fabricante
# esconde el selector (ColorOS, MIUI, EMUI...).
#
# Antes: en el teléfono activa Opciones de desarrollador y Depuración por USB,
# conecta el cable y acepta el diálogo de autorización.

AQUI="$(cd "$(dirname "$0")" && pwd)"
# adb: el del PATH, el del SDK de Android o el toolchain manual de ~/dev.
ADB="${ADB:-$(command -v adb || true)}"
for c in "${ANDROID_HOME:-}/platform-tools/adb" "${ANDROID_SDK_ROOT:-}/platform-tools/adb" "$HOME/Library/Android/sdk/platform-tools/adb" "$HOME/dev/android-toolchain/sdk/platform-tools/adb"; do
  [[ -z "$ADB" && -x "$c" ]] && ADB="$c"
done
COMPONENTE="local.pibox.novaphone/.NovaVoiceService"

if [[ -z "$ADB" || ! -x "$ADB" ]]; then
  echo "No encuentro adb. Instala platform-tools o exporta ADB=/ruta/a/adb"
  exit 1
fi

echo "Buscando el teléfono…"
"$ADB" wait-for-device
"$ADB" devices | tail -n +2

echo
echo "Antes:"
echo "  voice_interaction_service = $("$ADB" shell settings get secure voice_interaction_service)"
echo "  assistant                 = $("$ADB" shell settings get secure assistant)"

"$ADB" shell settings put secure voice_interaction_service "$COMPONENTE"
"$ADB" shell settings put secure assistant "$COMPONENTE"

echo
echo "Después:"
echo "  voice_interaction_service = $("$ADB" shell settings get secure voice_interaction_service)"
echo "  assistant                 = $("$ADB" shell settings get secure assistant)"
echo
echo "Listo. Mantén presionado el botón de encendido para probarlo."
echo "Para devolverlo a Google:"
echo "  $ADB shell settings put secure voice_interaction_service com.google.android.googlequicksearchbox/com.google.android.voiceinteraction.GsaVoiceInteractionService"
