plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

android {
    namespace = "local.pibox.novaphone"
    compileSdk = 35

    defaultConfig {
        applicationId = "local.pibox.novaphone"
        minSdk = 29
        targetSdk = 35
        versionCode = 4
        versionName = "1.3"

        // Solo arm64: es lo que usa cualquier teléfono actual. Con las cuatro
        // arquitecturas de Vosk el APK pasaba de 78 MB.
        ndk { abiFilters += listOf("arm64-v8a") }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions {
        jvmTarget = "17"
    }
}

// Nada de AndroidX a propósito: solo el framework de Android.
// La única librería es Vosk, para oír "nova" sin mandar audio a ningún lado.
dependencies {
    implementation("com.alphacephei:vosk-android:0.3.47")
}
