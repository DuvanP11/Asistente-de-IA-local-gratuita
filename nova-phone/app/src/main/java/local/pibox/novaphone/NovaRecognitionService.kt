package local.pibox.novaphone

import android.content.Intent
import android.speech.RecognitionService
import android.speech.SpeechRecognizer

/**
 * Obligatorio por metadata: un VoiceInteractionService debe declarar un
 * servicio de reconocimiento. Flux no reemplaza al dictado del sistema —usa el
 * de Android—, así que este solo existe para satisfacer al framework.
 */
class NovaRecognitionService : RecognitionService() {
    override fun onStartListening(intent: Intent?, callback: Callback?) {
        callback?.error(SpeechRecognizer.ERROR_CLIENT)
    }

    override fun onCancel(callback: Callback?) {}
    override fun onStopListening(callback: Callback?) {}
}
