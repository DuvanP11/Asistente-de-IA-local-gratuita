package local.pibox.novaphone

import android.Manifest
import android.app.Activity
import android.app.SearchManager
import android.content.ActivityNotFoundException
import android.content.ContentUris
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.hardware.camera2.CameraCharacteristics
import android.hardware.camera2.CameraManager
import android.media.AudioManager
import android.net.Uri
import android.provider.AlarmClock
import android.provider.CalendarContract
import android.provider.ContactsContract
import android.provider.MediaStore
import android.view.KeyEvent
import org.json.JSONObject
import java.text.Normalizer
import java.text.SimpleDateFormat
import java.util.Calendar
import java.util.Locale

/**
 * Ejecuta en el teléfono lo que Nova decidió. Cada función devuelve la frase
 * que conviene decir en voz alta; si devuelve "", se usa el "decir" que mandó
 * Nova. Ninguna lanza: los problemas se cuentan hablando, no crasheando.
 */
object Acciones {

    /** Colombia. Se antepone cuando el contacto está guardado sin indicativo. */
    private const val INDICATIVO = "57"

    fun ejecutar(act: Activity, accion: String, p: JSONObject): String = try {
        when (accion) {
            "llamar" -> llamar(act, p.optString("contacto"))
            "mensaje" -> mensaje(act, p.optString("contacto"), p.optString("texto"))
            "musica" -> musica(act, p.optString("control", "reproducir"), p.optString("busqueda"))
            "abrir_app" -> abrirApp(act, p.optString("app"))
            "calendario" -> calendario(act, p.optString("cuando", "hoy"))
            "alarma" -> alarma(act, p.optString("hora"))
            "temporizador" -> temporizador(act, p.optInt("minutos", 0))
            "volumen" -> volumen(act, p.optString("control"), p.optInt("nivel", -1))
            "linterna" -> linterna(act, p.optString("estado", "encender"))
            "tocar" -> tocar(p.optString("que"))
            "escribir" -> escribir(p.optString("texto"))
            "leer_pantalla" -> leerPantalla()
            "navegar" -> navegar(p.optString("a", "atras"))
            else -> ""   // "responder": no hay nada que ejecutar
        }
    } catch (e: SecurityException) {
        "Me falta un permiso para eso. Ábreme y dámelo."
    } catch (e: ActivityNotFoundException) {
        "No encontré una app que haga eso."
    } catch (e: Exception) {
        "No pude: ${e.message ?: "algo salió mal"}"
    }

    // ------------------------------------------------------------- contactos

    private fun tienePermiso(ctx: Context, permiso: String) =
        ctx.checkSelfPermission(permiso) == PackageManager.PERMISSION_GRANTED

    private fun buscarNumero(ctx: Context, nombre: String): Pair<String, String>? {
        if (nombre.isBlank() || !tienePermiso(ctx, Manifest.permission.READ_CONTACTS)) return null
        val uri = Uri.withAppendedPath(
            ContactsContract.CommonDataKinds.Phone.CONTENT_FILTER_URI, Uri.encode(nombre)
        )
        val cols = arrayOf(
            ContactsContract.CommonDataKinds.Phone.NUMBER,
            ContactsContract.CommonDataKinds.Phone.DISPLAY_NAME
        )
        ctx.contentResolver.query(uri, cols, null, null, null)?.use { c ->
            if (c.moveToFirst()) return c.getString(0) to c.getString(1)
        }
        return null
    }

    private fun aInternacional(numero: String): String {
        val limpio = numero.filter { it.isDigit() || it == '+' }
        return when {
            limpio.startsWith("+") -> limpio.removePrefix("+")
            limpio.length == 10 -> INDICATIVO + limpio    // celular colombiano sin indicativo
            else -> limpio
        }
    }

    private fun llamar(act: Activity, contacto: String): String {
        if (contacto.isBlank()) return "¿A quién llamo?"
        val hallado = buscarNumero(act, contacto) ?: return "No encontré a $contacto en tus contactos."
        val (numero, nombre) = hallado
        val uri = Uri.parse("tel:" + Uri.encode(numero))
        return if (tienePermiso(act, Manifest.permission.CALL_PHONE)) {
            act.startActivity(Intent(Intent.ACTION_CALL, uri))
            "Llamando a $nombre."
        } else {
            // Sin permiso de llamada: al menos deja el número marcado.
            act.startActivity(Intent(Intent.ACTION_DIAL, uri))
            "Te dejé marcado el número de $nombre."
        }
    }

    private fun mensaje(act: Activity, contacto: String, texto: String): String {
        if (contacto.isBlank()) return "¿A quién le escribo?"
        val hallado = buscarNumero(act, contacto) ?: return "No encontré a $contacto en tus contactos."
        val (numero, nombre) = hallado
        val whatsapp = try {
            act.packageManager.getPackageInfo("com.whatsapp", 0); true
        } catch (e: PackageManager.NameNotFoundException) {
            false
        }
        if (whatsapp) {
            val url = "https://wa.me/${aInternacional(numero)}?text=${Uri.encode(texto)}"
            act.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)))
            // Con el servicio de accesibilidad encendido, Nova toca el botón de
            // enviar por ti; sin él, el chat queda abierto con el texto escrito.
            val manos = ManosService.instancia
            return if (manos != null) {
                manos.enviarMensajeCuandoCargue()
                "Mensaje enviado a $nombre."
            } else {
                "Te abrí el chat de $nombre."
            }
        }
        act.startActivity(
            Intent(Intent.ACTION_SENDTO, Uri.parse("smsto:$numero")).putExtra("sms_body", texto)
        )
        return "Te abrí el mensaje para $nombre."
    }

    // ----------------------------------------------------------------- música

    private fun musica(act: Activity, control: String, busqueda: String): String {
        if (busqueda.isNotBlank()) {
            val i = Intent(MediaStore.INTENT_ACTION_MEDIA_PLAY_FROM_SEARCH).apply {
                putExtra(SearchManager.QUERY, busqueda)
                putExtra(MediaStore.EXTRA_MEDIA_FOCUS, MediaStore.Audio.Artists.ENTRY_CONTENT_TYPE)
            }
            act.startActivity(i)
            return ""
        }
        val tecla = when (control) {
            "pausar" -> KeyEvent.KEYCODE_MEDIA_PAUSE
            "siguiente" -> KeyEvent.KEYCODE_MEDIA_NEXT
            "anterior" -> KeyEvent.KEYCODE_MEDIA_PREVIOUS
            else -> KeyEvent.KEYCODE_MEDIA_PLAY
        }
        // Le llega al reproductor que esté sonando, sea cual sea.
        val am = act.getSystemService(AudioManager::class.java)
        am.dispatchMediaKeyEvent(KeyEvent(KeyEvent.ACTION_DOWN, tecla))
        am.dispatchMediaKeyEvent(KeyEvent(KeyEvent.ACTION_UP, tecla))
        return ""
    }

    // ------------------------------------------------------------------- apps

    private fun sinTildes(s: String) =
        Normalizer.normalize(s.lowercase(Locale("es")), Normalizer.Form.NFD)
            .replace(Regex("\\p{Mn}+"), "")

    fun appsInstaladas(ctx: Context): List<Pair<String, String>> {
        val pm = ctx.packageManager
        val i = Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER)
        return pm.queryIntentActivities(i, 0).map {
            it.loadLabel(pm).toString() to it.activityInfo.packageName
        }.distinctBy { it.second }
    }

    private fun abrirApp(act: Activity, nombre: String): String {
        if (nombre.isBlank()) return "¿Cuál app abro?"
        val buscado = sinTildes(nombre).replace(" ", "")
        val apps = appsInstaladas(act)
        val elegida =
            apps.firstOrNull { sinTildes(it.first).replace(" ", "") == buscado }
                ?: apps.firstOrNull { sinTildes(it.first).replace(" ", "").startsWith(buscado) }
                ?: apps.firstOrNull { sinTildes(it.first).replace(" ", "").contains(buscado) }
                ?: apps.firstOrNull { sinTildes(it.second).contains(buscado) }
                ?: return "No tengo instalada ninguna app que se llame $nombre."
        val lanzar = act.packageManager.getLaunchIntentForPackage(elegida.second)
            ?: return "No pude abrir ${elegida.first}."
        act.startActivity(lanzar)
        return "Abriendo ${elegida.first}."
    }

    // ------------------------------------------------------------- calendario

    private fun calendario(act: Activity, cuando: String): String {
        if (!tienePermiso(act, Manifest.permission.READ_CALENDAR))
            return "Me falta el permiso del calendario."

        val dia = Calendar.getInstance().apply {
            set(Calendar.HOUR_OF_DAY, 0); set(Calendar.MINUTE, 0)
            set(Calendar.SECOND, 0); set(Calendar.MILLISECOND, 0)
        }
        val etiqueta: String
        when (cuando) {
            "manana" -> { dia.add(Calendar.DAY_OF_YEAR, 1); etiqueta = "mañana" }
            "semana" -> etiqueta = "esta semana"
            else -> etiqueta = "hoy"
        }
        val inicio = dia.timeInMillis
        val fin = dia.timeInMillis + if (cuando == "semana") 7L * 86_400_000 else 86_400_000

        val uri = CalendarContract.Instances.CONTENT_URI.buildUpon()
        ContentUris.appendId(uri, inicio)
        ContentUris.appendId(uri, fin)
        val cols = arrayOf(
            CalendarContract.Instances.TITLE,
            CalendarContract.Instances.BEGIN,
            CalendarContract.Instances.ALL_DAY
        )

        val hora = SimpleDateFormat("h:mm a", Locale("es"))
        val eventos = mutableListOf<String>()
        act.contentResolver.query(uri.build(), cols, null, null, CalendarContract.Instances.BEGIN)
            ?.use { c ->
                while (c.moveToNext() && eventos.size < 5) {
                    val titulo = c.getString(0) ?: "sin título"
                    if (c.getInt(2) == 1) eventos.add(titulo)
                    else eventos.add("$titulo a las ${hora.format(c.getLong(1))}")
                }
            }

        return when {
            eventos.isEmpty() -> "No tienes nada agendado $etiqueta."
            eventos.size == 1 -> "$etiqueta tienes ${eventos[0]}."
            else -> "$etiqueta tienes ${eventos.size} cosas: " + eventos.joinToString(", ") + "."
        }
    }

    // ---------------------------------------------------------------- sistema

    private fun alarma(act: Activity, horaTexto: String): String {
        val partes = horaTexto.split(":")
        val h = partes.getOrNull(0)?.toIntOrNull() ?: return "¿A qué hora?"
        val m = partes.getOrNull(1)?.toIntOrNull() ?: 0
        act.startActivity(
            Intent(AlarmClock.ACTION_SET_ALARM)
                .putExtra(AlarmClock.EXTRA_HOUR, h)
                .putExtra(AlarmClock.EXTRA_MINUTES, m)
                .putExtra(AlarmClock.EXTRA_SKIP_UI, true)
        )
        return "Alarma puesta a las %d:%02d.".format(h, m)
    }

    private fun temporizador(act: Activity, minutos: Int): String {
        if (minutos <= 0) return "¿De cuántos minutos?"
        act.startActivity(
            Intent(AlarmClock.ACTION_SET_TIMER)
                .putExtra(AlarmClock.EXTRA_LENGTH, minutos * 60)
                .putExtra(AlarmClock.EXTRA_SKIP_UI, true)
        )
        return "Temporizador de $minutos minutos."
    }

    private fun volumen(act: Activity, control: String, nivel: Int): String {
        val am = act.getSystemService(AudioManager::class.java)
        val canal = AudioManager.STREAM_MUSIC
        if (nivel in 0..100) {
            val max = am.getStreamMaxVolume(canal)
            am.setStreamVolume(canal, (max * nivel / 100.0).toInt(), AudioManager.FLAG_SHOW_UI)
            return "Volumen en $nivel."
        }
        val ajuste = when (control) {
            "bajar" -> AudioManager.ADJUST_LOWER
            "silenciar" -> AudioManager.ADJUST_MUTE
            else -> AudioManager.ADJUST_RAISE
        }
        am.adjustStreamVolume(canal, ajuste, AudioManager.FLAG_SHOW_UI)
        return ""
    }

    // ------------------------------------------------------------------ manos

    private fun manos(): ManosService? = ManosService.instancia

    private fun tocar(que: String): String {
        val m = manos() ?: return "Necesito el permiso de accesibilidad para tocar cosas."
        return if (m.tocar(que)) "" else "No encontré «$que» en la pantalla."
    }

    private fun escribir(texto: String): String {
        val m = manos() ?: return "Necesito el permiso de accesibilidad para escribir."
        return if (m.escribir(texto)) "" else "No hay dónde escribir aquí."
    }

    private fun leerPantalla(): String {
        val m = manos() ?: return "Necesito el permiso de accesibilidad para leer la pantalla."
        val textos = m.leerPantalla()
        return if (textos.isEmpty()) "No veo texto en la pantalla."
        else "Veo: " + textos.take(12).joinToString(". ")
    }

    private fun navegar(a: String): String {
        val m = manos() ?: return "Necesito el permiso de accesibilidad para eso."
        return if (m.navegar(a)) "" else "No pude."
    }

    private fun linterna(act: Activity, estado: String): String {
        val cm = act.getSystemService(CameraManager::class.java)
        val camara = cm.cameraIdList.firstOrNull {
            cm.getCameraCharacteristics(it).get(CameraCharacteristics.FLASH_INFO_AVAILABLE) == true
        } ?: return "Este teléfono no tiene linterna."
        cm.setTorchMode(camara, estado != "apagar")
        return ""
    }
}
