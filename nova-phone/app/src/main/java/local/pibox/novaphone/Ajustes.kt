package local.pibox.novaphone

import android.content.Context

/** Dónde vive Nova y con qué token se le habla. */
object Ajustes {
    private const val ARCHIVO = "nova"

    fun url(ctx: Context): String =
        ctx.getSharedPreferences(ARCHIVO, Context.MODE_PRIVATE).getString("url", "") ?: ""

    fun token(ctx: Context): String =
        ctx.getSharedPreferences(ARCHIVO, Context.MODE_PRIVATE).getString("token", "") ?: ""

    fun guardar(ctx: Context, url: String, token: String) {
        ctx.getSharedPreferences(ARCHIVO, Context.MODE_PRIVATE).edit()
            .putString("url", url.trim().trimEnd('/'))
            .putString("token", token.trim())
            .apply()
    }

    fun configurado(ctx: Context): Boolean = url(ctx).isNotEmpty() && token(ctx).isNotEmpty()
}
