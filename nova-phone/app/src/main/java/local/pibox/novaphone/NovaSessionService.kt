package local.pibox.novaphone

import android.content.Context
import android.content.Intent
import android.os.Bundle
import android.service.voice.VoiceInteractionSession
import android.service.voice.VoiceInteractionSessionService

/** La sesión que abre el sistema con el gesto del asistente. */
class NovaSessionService : VoiceInteractionSessionService() {
    override fun onNewSession(args: Bundle?): VoiceInteractionSession = NovaSession(this)
}

/**
 * No dibuja nada propio: lanza la pantalla de Nova y se quita del medio.
 * Toda la lógica vive en AsistenteActivity.
 */
class NovaSession(private val ctx: Context) : VoiceInteractionSession(ctx) {
    override fun onShow(args: Bundle?, showFlags: Int) {
        super.onShow(args, showFlags)
        ctx.startActivity(
            Intent(ctx, AsistenteActivity::class.java)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP)
        )
        hide()
    }
}
