#!/bin/zsh
# Instala Flux por USB, saltando el bloqueo de Play Protect, y de paso la deja
# como asistente del sistema y con los permisos ya concedidos.
#
# Antes, en el teléfono:
#   Ajustes › Acerca del teléfono › toca 7 veces "Número de compilación"
#   Ajustes › Opciones de desarrollador › Depuración por USB (activar)
#   Conecta el cable y acepta el diálogo "¿Permitir depuración USB?"

AQUI="$(cd "$(dirname "$0")" && pwd)"
# adb: el del PATH, el del SDK de Android o el toolchain manual de ~/dev.
ADB="${ADB:-$(command -v adb || true)}"
for c in "${ANDROID_HOME:-}/platform-tools/adb" "${ANDROID_SDK_ROOT:-}/platform-tools/adb" "$HOME/Library/Android/sdk/platform-tools/adb" "$HOME/dev/android-toolchain/sdk/platform-tools/adb"; do
  [[ -z "$ADB" && -x "$c" ]] && ADB="$c"
done
APK="${APK:-$AQUI/app/build/outputs/apk/debug/app-debug.apk}"
COMPONENTE="local.pibox.novaphone/.NovaVoiceService"

[[ -n "$ADB" && -x "$ADB" ]] || { echo "No encuentro adb. Instala platform-tools o exporta ADB=/ruta/a/adb"; exit 1 }
[[ -f "$APK" ]] || { echo "No encuentro el APK. Compila primero con ./compilar.sh"; exit 1 }

echo "Esperando el teléfono (conecta el cable y acepta la depuración)…"
"$ADB" wait-for-device
echo "Conectado: $("$ADB" shell getprop ro.product.model 2>/dev/null)  Android $("$ADB" shell getprop ro.build.version.release 2>/dev/null)"
echo

# -r reinstala conservando datos, -g concede los permisos de una vez.
echo "Instalando…"
if ! "$ADB" install -r -g "$APK"; then
  echo
  echo "Si falló por Play Protect, apágalo un momento:"
  echo "  Play Store › tu foto › Play Protect › engranaje › Analizar apps con Play Protect (off)"
  exit 1
fi

echo
echo "Poniéndola como asistente del sistema…"
"$ADB" shell settings put secure voice_interaction_service "$COMPONENTE"
"$ADB" shell settings put secure assistant "$COMPONENTE"
echo "  voice_interaction_service = $("$ADB" shell settings get secure voice_interaction_service)"
echo "  assistant                 = $("$ADB" shell settings get secure assistant)"

echo
echo "Abriendo la app…"
"$ADB" shell monkey -p local.pibox.novaphone -c android.intent.category.LAUNCHER 1 >/dev/null 2>&1

cat <<'FIN'

Falta hacer a mano en el teléfono (Android no deja hacerlo por cable):

  1. Accesibilidad: Ajustes › App Flux › (⋮ arriba a la derecha) ›
     "Permitir configuración restringida".  Sin eso el interruptor de
     Accesibilidad aparece en gris para apps instaladas por fuera de la tienda.
  2. Luego: botón "Activar las manos" dentro de Flux.
  3. Botón "Permitir mostrarme sobre otras apps".
  4. Botón "Que la batería no me mate" + inicio automático en los ajustes de tu marca.

Para devolver el asistente a Google:
  adb shell settings put secure voice_interaction_service com.google.android.googlequicksearchbox/com.google.android.voiceinteraction.GsaVoiceInteractionService
FIN
