package local.pibox.novaphone

import android.Manifest
import android.app.Activity
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.speech.RecognitionListener
import android.speech.RecognizerIntent
import android.speech.SpeechRecognizer
import android.speech.tts.TextToSpeech
import android.speech.tts.UtteranceProgressListener
import android.view.Gravity
import android.widget.LinearLayout
import android.widget.TextView
import java.util.Locale

/**
 * La cara del asistente. La abre el gesto del sistema (botón de encendido) o
 * el botón de prueba: escucha, le pregunta a Nova, ejecuta y contesta hablando.
 */
class AsistenteActivity : Activity(), RecognitionListener {

    private lateinit var titulo: TextView
    private lateinit var detalle: TextView
    private var reconocedor: SpeechRecognizer? = null
    private var voz: TextToSpeech? = null
    private var vozLista = false
    private var pendiente: String? = null

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setTitle("Nova")

        val caja = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(56, 56, 56, 56)
            gravity = Gravity.CENTER_HORIZONTAL
        }
        titulo = TextView(this).apply {
            textSize = 22f
            gravity = Gravity.CENTER
            text = "…"
        }
        detalle = TextView(this).apply {
            textSize = 16f
            gravity = Gravity.CENTER
            setPadding(0, 24, 0, 0)
        }
        caja.addView(titulo)
        caja.addView(detalle)
        setContentView(caja)

        voz = TextToSpeech(this) { estado ->
            if (estado == TextToSpeech.SUCCESS) {
                voz?.language = Locale("es", "CO")
                voz?.setOnUtteranceProgressListener(object : UtteranceProgressListener() {
                    override fun onStart(id: String?) {}
                    override fun onDone(id: String?) = cerrarPronto()
                    @Deprecated("compatibilidad")
                    override fun onError(id: String?) = cerrarPronto()
                })
                vozLista = true
                pendiente?.let { hablar(it); pendiente = null }
            }
        }

        when {
            !Ajustes.configurado(this) -> {
                titulo.text = "Falta configurarme"
                detalle.text = "Abre Nova y pon la dirección del Mac y el token."
                startActivity(Intent(this, MainActivity::class.java))
                finish()
            }
            checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED -> {
                titulo.text = "Me falta el micrófono"
                detalle.text = "Ábreme y dame el permiso."
            }
            else -> escuchar()
        }
    }

    // ------------------------------------------------------------- escuchar

    private fun escuchar() {
        titulo.text = "Te escucho…"
        if (!SpeechRecognizer.isRecognitionAvailable(this)) {
            terminarCon("Este teléfono no tiene reconocimiento de voz disponible.")
            return
        }
        val sr = SpeechRecognizer.createSpeechRecognizer(this)
        sr.setRecognitionListener(this)
        reconocedor = sr
        sr.startListening(
            Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH)
                .putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
                .putExtra(RecognizerIntent.EXTRA_LANGUAGE, "es-CO")
                .putExtra(RecognizerIntent.EXTRA_MAX_RESULTS, 1)
                .putExtra(RecognizerIntent.EXTRA_CALLING_PACKAGE, packageName)
        )
    }

    override fun onResults(resultados: Bundle?) {
        val dicho = resultados?.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)
            ?.firstOrNull()?.trim()
        if (dicho.isNullOrEmpty()) {
            terminarCon("No te entendí.")
            return
        }
        titulo.text = "«$dicho»"
        detalle.text = "Pensando…"
        preguntarANova(dicho)
    }

    override fun onPartialResults(p: Bundle?) {
        p?.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)?.firstOrNull()?.let {
            if (it.isNotBlank()) titulo.text = "«$it»"
        }
    }

    override fun onError(codigo: Int) {
        terminarCon(
            when (codigo) {
                SpeechRecognizer.ERROR_NO_MATCH, SpeechRecognizer.ERROR_SPEECH_TIMEOUT -> "No te escuché."
                SpeechRecognizer.ERROR_INSUFFICIENT_PERMISSIONS -> "Me falta el permiso del micrófono."
                SpeechRecognizer.ERROR_NETWORK, SpeechRecognizer.ERROR_NETWORK_TIMEOUT -> "El reconocimiento de voz se quedó sin red."
                else -> "No pude escucharte."
            }
        )
    }

    override fun onReadyForSpeech(p: Bundle?) {}
    override fun onBeginningOfSpeech() {}
    override fun onRmsChanged(v: Float) {}
    override fun onBufferReceived(b: ByteArray?) {}
    override fun onEndOfSpeech() { titulo.text = "Pensando…" }
    override fun onEvent(tipo: Int, datos: Bundle?) {}

    // ---------------------------------------------------------------- Nova

    private fun preguntarANova(texto: String) {
        val url = Ajustes.url(this)
        val token = Ajustes.token(this)
        val apps = Acciones.appsInstaladas(this).map { it.first }
        Thread {
            try {
                val orden = Puente.preguntar(url, token, texto, apps)
                runOnUiThread {
                    val propia = Acciones.ejecutar(this, orden.accion, orden.params)
                    terminarCon(propia.ifEmpty { orden.decir.ifEmpty { "Listo." } })
                }
            } catch (e: Exception) {
                runOnUiThread { terminarCon("No pude hablar con Nova: ${e.message}") }
            }
        }.start()
    }

    // ---------------------------------------------------------------- salida

    private fun terminarCon(frase: String) {
        titulo.text = frase
        detalle.text = ""
        hablar(frase)
    }

    private fun hablar(frase: String) {
        if (!vozLista) {
            pendiente = frase
            // Si el motor de voz nunca arranca, igual hay que cerrar.
            Handler(Looper.getMainLooper()).postDelayed({ if (!vozLista) finish() }, 4000)
            return
        }
        voz?.speak(frase, TextToSpeech.QUEUE_FLUSH, null, "nova")
    }

    private fun cerrarPronto() {
        Handler(Looper.getMainLooper()).postDelayed({ finish() }, 600)
    }

    override fun onDestroy() {
        reconocedor?.destroy()
        voz?.shutdown()
        super.onDestroy()
    }
}
