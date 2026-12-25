package local.pibox.novaphone

import android.accessibilityservice.AccessibilityService
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityNodeInfo
import java.text.Normalizer
import java.util.Locale

/**
 * Las "manos" de Flux: toca, escribe y lee lo que hay en pantalla en cualquier
 * app, como si fueras tú.
 *
 * Es el permiso más fuerte que se le puede dar a una app en Android. Nada de lo
 * que ve sale del teléfono: solo se usa para ejecutar lo que pediste.
 */
class ManosService : AccessibilityService() {

    companion object {
        @Volatile
        var instancia: ManosService? = null

        fun activo(): Boolean = instancia != null
    }

    private val hilo = Handler(Looper.getMainLooper())

    override fun onServiceConnected() {
        super.onServiceConnected()
        instancia = this
    }

    override fun onDestroy() {
        instancia = null
        super.onDestroy()
    }

    override fun onAccessibilityEvent(evento: AccessibilityEvent?) {}
    override fun onInterrupt() {}

    // ------------------------------------------------------------ buscar

    private fun limpio(s: CharSequence?): String =
        Normalizer.normalize((s ?: "").toString().lowercase(Locale("es")), Normalizer.Form.NFD)
            .replace(Regex("\\p{Mn}+"), "")
            .trim()

    /** Recorre el árbol de la pantalla hasta que [prueba] diga que sí. */
    private fun buscar(
        nodo: AccessibilityNodeInfo?,
        prueba: (AccessibilityNodeInfo) -> Boolean
    ): AccessibilityNodeInfo? {
        if (nodo == null) return null
        if (prueba(nodo)) return nodo
        for (i in 0 until nodo.childCount) {
            val hallado = buscar(nodo.getChild(i), prueba)
            if (hallado != null) return hallado
        }
        return null
    }

    /** El nodo con el texto casi nunca es el que recibe el toque: sube al padre. */
    private fun clicEn(nodo: AccessibilityNodeInfo): Boolean {
        var actual: AccessibilityNodeInfo? = nodo
        var saltos = 0
        while (actual != null && saltos < 6) {
            if (actual.isClickable) return actual.performAction(AccessibilityNodeInfo.ACTION_CLICK)
            actual = actual.parent
            saltos++
        }
        return nodo.performAction(AccessibilityNodeInfo.ACTION_CLICK)
    }

    // ------------------------------------------------------------ acciones

    fun tocar(texto: String): Boolean {
        val buscado = limpio(texto)
        if (buscado.isEmpty()) return false
        val nodo = buscar(rootInActiveWindow) { n ->
            n.isVisibleToUser &&
                (limpio(n.text).contains(buscado) || limpio(n.contentDescription).contains(buscado))
        } ?: return false
        return clicEn(nodo)
    }

    fun escribir(texto: String): Boolean {
        val campo = findFocus(AccessibilityNodeInfo.FOCUS_INPUT)
            ?: buscar(rootInActiveWindow) { it.isVisibleToUser && it.isEditable }
            ?: return false
        val args = Bundle().apply {
            putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, texto)
        }
        return campo.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, args)
    }

    fun leerPantalla(limite: Int = 40): List<String> {
        val visto = LinkedHashSet<String>()
        fun recorrer(nodo: AccessibilityNodeInfo?) {
            if (nodo == null || visto.size >= limite) return
            val t = (nodo.text ?: nodo.contentDescription ?: "").toString().trim()
            if (t.isNotEmpty() && t.length < 120 && nodo.isVisibleToUser) visto.add(t)
            for (i in 0 until nodo.childCount) recorrer(nodo.getChild(i))
        }
        recorrer(rootInActiveWindow)
        return visto.toList()
    }

    fun navegar(a: String): Boolean = performGlobalAction(
        when (a) {
            "inicio" -> GLOBAL_ACTION_HOME
            "recientes" -> GLOBAL_ACTION_RECENTS
            "notificaciones" -> GLOBAL_ACTION_NOTIFICATIONS
            else -> GLOBAL_ACTION_BACK
        }
    )

    /**
     * WhatsApp tarda en abrir el chat, así que hay que insistir un rato hasta
     * que aparezca el botón de enviar. Sin esto el toque llega a una pantalla
     * que todavía no existe.
     */
    fun enviarMensajeCuandoCargue(intentos: Int = 24) {
        hilo.postDelayed({
            val raiz = rootInActiveWindow
            val boton = raiz?.findAccessibilityNodeInfosByViewId("com.whatsapp:id/send")?.firstOrNull()
                ?: buscar(raiz) { n ->
                    n.isVisibleToUser && limpio(n.contentDescription).let {
                        it == "enviar" || it == "send"
                    }
                }
            val listo = boton?.let { clicEn(it) } ?: false
            if (!listo && intentos > 0) enviarMensajeCuandoCargue(intentos - 1)
        }, 500)
    }
}
