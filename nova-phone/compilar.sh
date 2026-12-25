#!/bin/zsh
# Compila el APK de Flux para el teléfono.
#
#   ./compilar.sh            -> app/build/outputs/apk/debug/app-debug.apk
#
# Necesita: JDK 17 o superior, el SDK de Android (plataforma 35 y build-tools
# 35) y Gradle 8.9 o superior. Si no tienes nada de eso, lo más fácil es
# instalar Android Studio, que trae los tres, y abrir esta carpeta con él.
# Variables que se respetan: JAVA_HOME, ANDROID_HOME / ANDROID_SDK_ROOT, GRADLE.
set -e
AQUI="$(cd "$(dirname "$0")" && pwd)"
cd "$AQUI"

# ── Modelo de voz ─────────────────────────────────────────────────────
[[ -f app/src/main/assets/model-es/am/final.mdl ]] || ./bajar-modelo-vosk.sh

# ── JDK ───────────────────────────────────────────────────────────────
if [[ -z "${JAVA_HOME:-}" ]]; then
  for v in 21 17; do
    J="$(/usr/libexec/java_home -v $v 2>/dev/null || true)"
    [[ -n "$J" ]] && { export JAVA_HOME="$J"; break }
  done
fi
[[ -z "${JAVA_HOME:-}" && -d "$HOME/dev/android-toolchain/jdk/Contents/Home" ]] && export JAVA_HOME="$HOME/dev/android-toolchain/jdk/Contents/Home"
[[ -n "${JAVA_HOME:-}" ]] || { echo "No encuentro un JDK 17+. Instálalo (brew install --cask temurin@21) o exporta JAVA_HOME."; exit 1 }
echo "JDK:    $JAVA_HOME"

# ── SDK de Android ────────────────────────────────────────────────────
SDK="${ANDROID_HOME:-${ANDROID_SDK_ROOT:-}}"
for c in "$HOME/Library/Android/sdk" "$HOME/dev/android-toolchain/sdk"; do
  [[ -z "$SDK" && -d "$c" ]] && SDK="$c"
done
[[ -n "$SDK" ]] || { echo "No encuentro el SDK de Android. Instala Android Studio o exporta ANDROID_HOME."; exit 1 }
echo "sdk.dir=$SDK" > local.properties     # local.properties no se versiona
echo "SDK:    $SDK"

# ── Gradle ────────────────────────────────────────────────────────────
G="${GRADLE:-$(command -v gradle || true)}"
[[ -z "$G" && -x "$HOME/dev/android-toolchain/gradle/bin/gradle" ]] && G="$HOME/dev/android-toolchain/gradle/bin/gradle"
[[ -n "$G" ]] || { echo "No encuentro Gradle 8.9+. Instálalo (brew install gradle) o exporta GRADLE=/ruta/a/gradle."; exit 1 }
echo "Gradle: $G"

"$G" assembleDebug
APK="$AQUI/app/build/outputs/apk/debug/app-debug.apk"
echo
echo "APK listo: $APK"
echo "Instálalo con ./instalar-por-cable.sh o desde el Mac con ./start_phone_bridge.sh (el teléfono lo baja de /apk)."
