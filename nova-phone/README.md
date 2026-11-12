# Nova en el teléfono

Nova (en el Mac) piensa; el teléfono ejecuta. La app de Android escucha, manda
lo que dijiste al Mac por la red local, recibe una acción y la hace: llamar,
poner música, abrir apps, leer el calendario, alarmas, volumen, linterna.

```
  [ voz ]  ->  app Android  --HTTP-->  phone_bridge.py  ->  Ollama / Nova
                    |                      (Mac)
                    v
             llamar, abrir app, calendario, música…
```

## 1. El Mac

```sh
./start_phone_bridge.sh          # desde la carpeta raíz del repositorio
```

Imprime la URL (`http://<ip-del-mac>:8757`) y el token. Déjalo abierto.
El token queda guardado en `config/phone_token.txt`; para rotarlo, bórralo y
vuelve a arrancar.

Requisitos: Ollama corriendo y el Mac y el teléfono en el **mismo WiFi**.

## 2. El teléfono

1. Instala `app/build/outputs/apk/debug/app-debug.apk` (hay que permitir
   "instalar apps desconocidas" desde donde lo abras). Con el puente encendido
   también lo puedes bajar desde el navegador del teléfono: `http://<ip-del-mac>:8757/apk`.
2. Abre **Nova**, escribe la URL y el token, y toca **Guardar y probar conexión**.
3. Toca **Dar permisos**: micrófono, contactos, llamadas y calendario.
4. Toca **Ponerme como asistente del sistema** y acepta.
5. Prueba con **Hablarle ahora**; después ya funciona con el gesto del sistema
   (mantener el botón de encendido, o deslizar desde una esquina inferior).

## Que se abra diciendo "nova"

Botón **Escuchar «nova» todo el tiempo**. Levanta un servicio en primer plano
con notificación fija que oye la palabra clave con Vosk (modelo pequeño de
español dentro del APK): todo pasa en el teléfono, sin internet.

Necesita dos permisos que no son los normales:

- **Mostrarme sobre otras apps** (`SYSTEM_ALERT_WINDOW`). Sin esto Android 10+
  no deja que un servicio en segundo plano abra una pantalla, así que oye
  "nova" y no pasa nada.
- **Que la batería no me mate.** ColorOS/MIUI matan el servicio a los minutos.
  Además conviene permitir el **inicio automático** en los ajustes del
  fabricante.

Detalles: mientras escucha, el micrófono está tomado; tras cada activación
espera 15 s antes de volver a armarse (`EscuchaService.kt`).

## Las manos (Accesibilidad)

Botón **Activar las manos**. Con el servicio de accesibilidad encendido Nova
puede tocar, escribir y leer lo que hay en pantalla en cualquier app
(`ManosService.kt`). Con eso:

- `mensaje` deja de abrir el chat y **envía** de verdad — busca el botón de
  enviar de WhatsApp (`com.whatsapp:id/send`) e insiste hasta 12 s mientras la
  app carga.
- aparecen `tocar`, `escribir`, `leer_pantalla` y `navegar`.

Sin el servicio, esas acciones contestan que falta el permiso y `mensaje`
vuelve a dejar el chat abierto: nada se rompe, solo hace menos.

Es el permiso más fuerte de Android: el servicio ve todo lo que se muestra en
pantalla. Todo se queda en el teléfono, pero conviene saberlo.

## Si no se deja poner como asistente

El botón pide el rol `ROLE_ASSISTANT`. Funciona porque la app declara un
`VoiceInteractionService` — sin eso el sistema lo niega siempre.

Cuando el fabricante esconde el selector (ColorOS manda "Asistente" a los
ajustes de Google), se pone por cable:

```sh
./poner-como-asistente.sh      # desde esta carpeta (nova-phone/)
```

Requiere Depuración por USB activada. Escribe `voice_interaction_service` y
`assistant` en los ajustes seguros, y al final imprime cómo devolverlo a Google.

## Lo que entiende

| Dices | Hace |
|---|---|
| "llama a mi mamá" | busca el contacto y marca |
| "escríbele a Juan que ya voy" | abre el chat de WhatsApp con el texto puesto |
| "pon música" / "ponme algo de Shakira" | play/pausa al reproductor, o busca en tu app de música |
| "abre WhatsApp" | abre la app instalada que coincida |
| "qué tengo hoy" / "qué tengo mañana" | lee tu calendario |
| "despiértame a las 6:30" | pone la alarma |
| "temporizador de 10 minutos" | pone el temporizador |
| "sube el volumen" | sube, baja o silencia |
| "enciende la linterna" | prende el flash |
| cualquier otra cosa | te la responde Nova hablando |

Para agregar una acción hay que tocar los dos lados: `ACCIONES` en
`phone_bridge.py` y el `when` de `Acciones.kt`.

## Límites que conviene saber

- **Solo en la red local.** Fuera de casa no alcanza al Mac. Se resuelve con
  una VPN tipo Tailscale, pero eso es otro montaje.
- **El Mac tiene que estar despierto** con el puente y Ollama corriendo.
- **WhatsApp no se manda solo.** Ninguna app puede tocar el botón de enviar por
  ti sin trucos de accesibilidad; el mensaje queda escrito y tú lo envías.
- **El reconocimiento de voz** es el de Android (Google). Sin conexión funciona
  solo si tienes el idioma descargado para reconocimiento sin red.
- Los números de contacto sin indicativo se asumen colombianos (`+57`); está en
  `INDICATIVO` dentro de `Acciones.kt`.

## Compilar

```sh
cd nova-phone
./compilar.sh
```

El script detecta el JDK (17+), el SDK de Android y Gradle (8.9+), **baja el
modelo de voz en español** (`./bajar-modelo-vosk.sh`, ~39 MB: no va en el
repositorio) y deja el APK en `app/build/outputs/apk/debug/app-debug.apk`.
Si tus herramientas están en sitios no estándar, exporta `JAVA_HOME`,
`ANDROID_HOME` o `GRADLE`. Con Android Studio instalado trae los tres.

El APK sale firmado con la llave de depuración: sirve para instalarlo a mano,
no para publicarlo.

Instalación completa en un equipo nuevo: [`../INSTALAR.md`](../INSTALAR.md), sección 8.
