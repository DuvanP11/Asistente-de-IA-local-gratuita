package local.pibox.novaphone

import android.Manifest
import android.app.Activity
import android.app.role.RoleManager
import android.content.Context
import android.content.Intent
import android.graphics.Color
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import android.text.InputType
import android.view.Gravity
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView

/** Configuración: dónde está Nova, permisos, rol de asistente y palabra clave. */
class MainActivity : Activity() {

    private lateinit var campoUrl: EditText
    private lateinit var campoToken: EditText
    private lateinit var estado: TextView
    private lateinit var diagnostico: TextView
    private lateinit var botonEscucha: Button

    private val permisos: Array<String>
        get() {
            val base = mutableListOf(
                Manifest.permission.RECORD_AUDIO,
                Manifest.permission.CALL_PHONE,
                Manifest.permission.READ_CONTACTS,
                Manifest.permission.READ_CALENDAR
            )
            if (Build.VERSION.SDK_INT >= 33) base.add("android.permission.POST_NOTIFICATIONS")
            return base.toTypedArray()
        }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        val caja = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(48, 64, 48, 64)
        }

        val version = try {
            packageManager.getPackageInfo(packageName, 0).versionName
        } catch (e: Exception) {
            "?"
        }
        caja.addView(TextView(this).apply {
            // Visible a propósito: es la forma rápida de saber si la instalación
            // quedó en la versión nueva o en la vieja.
            text = "Nova en tu teléfono  ·  v$version"
            textSize = 24f
            setPadding(0, 0, 0, 8)
        })
        caja.addView(TextView(this).apply {
            text = "Escribe la dirección que muestra el puente en el Mac y su token."
            setPadding(0, 0, 0, 32)
        })

        campoUrl = EditText(this).apply {
            hint = "http://192.168.1.X:8757"
            setText(Ajustes.url(this@MainActivity))
            inputType = InputType.TYPE_TEXT_VARIATION_URI
        }
        caja.addView(campoUrl)

        campoToken = EditText(this).apply {
            hint = "token"
            setText(Ajustes.token(this@MainActivity))
        }
        caja.addView(campoToken)

        caja.addView(boton("Guardar y probar conexión") { guardarYProbar() })
        caja.addView(boton("Dar permisos (micrófono, contactos, llamadas, calendario)") {
            requestPermissions(permisos, 1)
        })
        caja.addView(boton("Ponerme como asistente del sistema") { pedirRolAsistente() })
        caja.addView(boton("Permitir mostrarme sobre otras apps") { pedirSuperposicion() })
        caja.addView(boton("Que la batería no me mate") { pedirBateria() })
        caja.addView(boton("Activar las manos (Accesibilidad)") { pedirAccesibilidad() })

        botonEscucha = boton("Escuchar «nova» todo el tiempo") { alternarEscucha() }
        caja.addView(botonEscucha)

        caja.addView(boton("Hablarle ahora (prueba)") {
            startActivity(Intent(this, AsistenteActivity::class.java))
        })

        estado = TextView(this).apply {
            setPadding(0, 32, 0, 0)
            setTextIsSelectable(true)
        }
        caja.addView(estado)

        diagnostico = TextView(this).apply {
            setPadding(0, 24, 0, 0)
            textSize = 13f
            setTextColor(Color.GRAY)
        }
        caja.addView(diagnostico)

        setContentView(ScrollView(this).apply {
            addView(caja, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))
        })
    }

    override fun onResume() {
        super.onResume()
        pintarDiagnostico()
    }

    private fun boton(texto: String, alTocar: () -> Unit) = Button(this).apply {
        text = texto
        gravity = Gravity.CENTER
        setOnClickListener { alTocar() }
    }

    // -------------------------------------------------------------- estado

    private fun soyAsistente(): Boolean = try {
        val rm = getSystemService(RoleManager::class.java)
        rm != null && rm.isRoleHeld(RoleManager.ROLE_ASSISTANT)
    } catch (e: Exception) {
        false
    }

    private fun pintarDiagnostico() {
        val escuchando = EscuchaService.encendido(this)
        botonEscucha.text = if (escuchando) "Dejar de escuchar «nova»" else "Escuchar «nova» todo el tiempo"
        diagnostico.text = listOf(
            "asistente del sistema: " + (if (soyAsistente()) "sí" else "no"),
            "puedo mostrarme encima: " + (if (Settings.canDrawOverlays(this)) "sí" else "no"),
            "escuchando «nova»: " + (if (escuchando) "sí" else "no"),
            "manos (accesibilidad): " + (if (ManosService.activo()) "sí" else "no")
        ).joinToString("\n")
    }

    // -------------------------------------------------------------- acciones

    private fun guardarYProbar() {
        val url = campoUrl.text.toString().trim().trimEnd('/')
        val token = campoToken.text.toString().trim()
        Ajustes.guardar(this, url, token)
        estado.setTextColor(Color.GRAY)
        estado.text = "Probando…"
        Thread {
            val mensaje = try {
                val salud = Puente.salud(url)
                Puente.preguntar(url, token, "hola", emptyList())
                "Conectado.\n$salud"
            } catch (e: Exception) {
                "No conecté: ${e.message}\n\n¿Está corriendo phone_bridge.py? ¿Están en el mismo WiFi?"
            }
            runOnUiThread {
                estado.setTextColor(if (mensaje.startsWith("Conectado")) Color.rgb(0, 140, 0) else Color.RED)
                estado.text = mensaje
            }
        }.start()
    }

    private fun pedirRolAsistente() {
        try {
            val rm = getSystemService(RoleManager::class.java)
            if (rm != null && rm.isRoleAvailable(RoleManager.ROLE_ASSISTANT)) {
                if (rm.isRoleHeld(RoleManager.ROLE_ASSISTANT)) {
                    estado.text = "Ya soy el asistente del sistema."
                    return
                }
                startActivityForResult(rm.createRequestRoleIntent(RoleManager.ROLE_ASSISTANT), 7)
                return
            }
        } catch (e: Exception) {
            // sigue al plan B
        }
        planB()
    }

    /** Algunos fabricantes esconden el selector; se prueban las pantallas en orden. */
    private fun planB() {
        estado.setTextColor(Color.GRAY)
        estado.text = "Busca «Asistente digital» o «Aplicación de asistencia» y elige Nova.\n" +
                "Si ahí solo aparece Google, hay que ponerlo por cable desde el Mac (te digo cómo)."
        val intentos = listOf(
            "android.settings.MANAGE_DEFAULT_APPS_SETTINGS",
            "android.settings.VOICE_INPUT_SETTINGS",
            Settings.ACTION_SETTINGS
        )
        for (accion in intentos) {
            val i = Intent(accion)
            if (i.resolveActivity(packageManager) != null) {
                startActivity(i)
                return
            }
        }
    }

    private fun pedirSuperposicion() {
        if (Settings.canDrawOverlays(this)) {
            estado.text = "Ya puedo mostrarme sobre otras apps."
            return
        }
        startActivity(
            Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION, Uri.parse("package:$packageName"))
        )
    }

    private fun pedirBateria() {
        // Sin esto ColorOS y compañía matan la escucha a los pocos minutos.
        val i = Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, Uri.parse("package:$packageName"))
        if (i.resolveActivity(packageManager) != null) startActivity(i)
        else startActivity(Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS))
    }

    private fun pedirAccesibilidad() {
        if (ManosService.activo()) {
            estado.text = "Las manos ya están activas."
            return
        }
        estado.setTextColor(Color.GRAY)
        estado.text = "Busca «Nova» en la lista (a veces está en «Apps instaladas» " +
                "o «Servicios descargados») y actívala."
        startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS))
    }

    private fun alternarEscucha() {
        val servicio = Intent(this, EscuchaService::class.java)
        if (EscuchaService.encendido(this)) {
            stopService(servicio)
            EscuchaService.marcar(this, false)
            estado.text = "Dejé de escuchar."
        } else {
            if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != android.content.pm.PackageManager.PERMISSION_GRANTED) {
                requestPermissions(permisos, 1)
                return
            }
            startForegroundService(servicio)
            estado.text = "Escuchando. La primera vez tarda unos segundos en cargar el modelo."
        }
        pintarDiagnostico()
    }

    override fun onActivityResult(codigo: Int, resultado: Int, datos: Intent?) {
        super.onActivityResult(codigo, resultado, datos)
        if (codigo == 7) {
            if (resultado == RESULT_OK) {
                estado.setTextColor(Color.rgb(0, 140, 0))
                estado.text = "Listo: ya soy el asistente. Mantén presionado el botón de encendido."
            } else {
                estado.setTextColor(Color.RED)
                estado.text = "El sistema no me dio el rol."
                planB()
            }
            pintarDiagnostico()
        }
    }
}
