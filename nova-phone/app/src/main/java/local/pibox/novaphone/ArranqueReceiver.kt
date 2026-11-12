package local.pibox.novaphone

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent

/** Si la escucha estaba encendida, vuelve a armarla después de reiniciar. */
class ArranqueReceiver : BroadcastReceiver() {
    override fun onReceive(ctx: Context, intent: Intent) {
        if (intent.action == Intent.ACTION_BOOT_COMPLETED && EscuchaService.encendido(ctx)) {
            ctx.startForegroundService(Intent(ctx, EscuchaService::class.java))
        }
    }
}
