package local.pibox.novaphone

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import org.json.JSONObject
import org.vosk.Model
import org.vosk.Recognizer
import org.vosk.android.RecognitionListener
import org.vosk.android.SpeechService
import org.vosk.android.StorageService

/**
 * Se queda oyendo la palabra "nova" y abre el asistente cuando la escucha.
 *
 * Usa Vosk (modelo pequeño en español, dentro del APK): todo pasa en el
 * teléfono, sin internet y sin mandar audio a nadie. El reconocedor de Android
 * no sirve aquí porque no está pensado para escuchar sin parar.
 */
class EscuchaService : Service(), RecognitionListener {

    companion object {
        const val CANAL = "nova_escucha"
        const val ID_NOTIF = 1
        const val PALABRA = "nova"

        fun encendido(ctx: Context): Boolean =
            ctx.getSharedPreferences("nova", Context.MODE_PRIVATE).getBoolean("escuchando", false)

        fun marcar(ctx: Context, valor: Boolean) {
            ctx.getSharedPreferences("nova", Context.MODE_PRIVATE).edit()
                .putBoolean("escuchando", valor).apply()
        }
    }

    private var modelo: Model? = null
    private var reconocedor: SpeechService? = null
    private var dormido = false          // pausado mientras el asistente está abierto
    private val enHilo = Handler(Looper.getMainLooper())

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        startForeground(ID_NOTIF, notificacion("Preparando el oído…"))
        StorageService.unpack(this, "model-es", "modelo",
            { m -> modelo = m; escuchar() },
            { e -> avisar("No pude cargar el modelo: ${e.message}") })
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        marcar(this, true)
        return START_STICKY
    }

    private fun escuchar() {
        val m = modelo ?: return
        try {
            // Gramática de una sola palabra: más preciso y mucho más barato que
            // transcribir todo lo que se oye.
            val rec = try {
                Recognizer(m, 16000.0f, "[\"$PALABRA\", \"[unk]\"]")
            } catch (e: Exception) {
                Recognizer(m, 16000.0f)   // el modelo no acepta la gramática
            }
            reconocedor = SpeechService(rec, 16000.0f)
            reconocedor?.startListening(this)
            avisar("Escuchando: di «nova»")
        } catch (e: Exception) {
            avisar("No pude abrir el micrófono: ${e.message}")
        }
    }

    private fun oido(texto: String?) {
        if (dormido || texto.isNullOrBlank()) return
        if (!texto.contains(PALABRA, ignoreCase = true)) return
        dormido = true
        avisar("¡Te oí!")

        // Hay que soltar el micrófono: el asistente lo necesita para escuchar
        // la orden completa.
        reconocedor?.stop()
        reconocedor = null

        startActivity(
            Intent(this, AsistenteActivity::class.java)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP)
        )

        // Volver a armar el oído cuando el asistente ya terminó su turno.
        enHilo.postDelayed({
            dormido = false
            escuchar()
        }, 15_000)
    }

    // ---- callbacks de Vosk

    override fun onPartialResult(hipotesis: String?) = oido(extraer(hipotesis, "partial"))
    override fun onResult(hipotesis: String?) = oido(extraer(hipotesis, "text"))
    override fun onFinalResult(hipotesis: String?) {}
    override fun onError(e: Exception?) = avisar("Error: ${e?.message}")
    override fun onTimeout() {}

    private fun extraer(json: String?, campo: String): String? = try {
        if (json.isNullOrBlank()) null else JSONObject(json).optString(campo)
    } catch (e: Exception) {
        null
    }

    // ---- notificación

    private fun notificacion(texto: String): Notification {
        val nm = getSystemService(NotificationManager::class.java)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            nm.createNotificationChannel(
                NotificationChannel(CANAL, "Nova escuchando", NotificationManager.IMPORTANCE_LOW)
            )
        }
        val abrir = PendingIntent.getActivity(
            this, 0, Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
        )
        return Notification.Builder(this, CANAL)
            .setContentTitle("Nova")
            .setContentText(texto)
            .setSmallIcon(android.R.drawable.ic_btn_speak_now)
            .setContentIntent(abrir)
            .setOngoing(true)
            .build()
    }

    private fun avisar(texto: String) {
        getSystemService(NotificationManager::class.java).notify(ID_NOTIF, notificacion(texto))
    }

    override fun onDestroy() {
        marcar(this, false)
        reconocedor?.shutdown()
        modelo?.close()
        super.onDestroy()
    }
}
