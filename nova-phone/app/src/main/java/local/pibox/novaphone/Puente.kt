package local.pibox.novaphone

import org.json.JSONArray
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL

/** Lo que Flux decidió que hay que hacer. */
data class Orden(val accion: String, val params: JSONObject, val decir: String)

/**
 * Habla con phone_bridge.py en el Mac. Todo esto va en un hilo aparte:
 * llamarlo desde el hilo principal revienta con NetworkOnMainThreadException.
 */
object Puente {

    fun preguntar(url: String, token: String, texto: String, apps: List<String>): Orden {
        val cuerpo = JSONObject()
            .put("texto", texto)
            .put("apps", JSONArray(apps))
        val respuesta = post("$url/phone/intent", token, cuerpo, lecturaMs = 120_000)
        val j = JSONObject(respuesta)
        return Orden(
            accion = j.optString("accion", "responder"),
            params = j.optJSONObject("params") ?: JSONObject(),
            decir = j.optString("decir", "")
        )
    }

    /** Para el botón de probar conexión. Devuelve el JSON crudo de /health. */
    fun salud(url: String): String {
        val con = (URL("$url/health").openConnection() as HttpURLConnection).apply {
            requestMethod = "GET"
            connectTimeout = 5_000
            readTimeout = 10_000
        }
        try {
            val codigo = con.responseCode
            val texto = (if (codigo in 200..299) con.inputStream else con.errorStream)
                ?.bufferedReader()?.use { it.readText() } ?: ""
            if (codigo !in 200..299) throw RuntimeException("El Mac respondió $codigo")
            return texto
        } finally {
            con.disconnect()
        }
    }

    private fun post(destino: String, token: String, cuerpo: JSONObject, lecturaMs: Int): String {
        val con = (URL(destino).openConnection() as HttpURLConnection).apply {
            requestMethod = "POST"
            connectTimeout = 5_000
            readTimeout = lecturaMs
            doOutput = true
            setRequestProperty("Content-Type", "application/json; charset=utf-8")
            setRequestProperty("Authorization", "Bearer $token")
        }
        try {
            con.outputStream.use { it.write(cuerpo.toString().toByteArray(Charsets.UTF_8)) }
            val codigo = con.responseCode
            val texto = (if (codigo in 200..299) con.inputStream else con.errorStream)
                ?.bufferedReader()?.use { it.readText() } ?: ""
            if (codigo == 401) throw RuntimeException("Token rechazado por el Mac")
            if (codigo !in 200..299) throw RuntimeException("El Mac respondió $codigo")
            return texto
        } finally {
            con.disconnect()
        }
    }
}
