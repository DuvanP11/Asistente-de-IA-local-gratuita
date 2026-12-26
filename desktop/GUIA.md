# Guía de Flux paso a paso

Flux es un asistente de IA hecho por [Fluxa](https://fluxa-ia.com). Funciona en computadores con Windows, y en iPhone,
iPad y Android. La misma guía aparece dentro de la app la primera vez que la abres.

## 1. Instala Flux

### En un computador con Windows 10 u 11

1. Descarga **[Flux-Desktop-Setup.exe](https://github.com/DuvanP11/Asistente-de-IA-local-gratuita/releases/latest/download/Flux-Desktop-Setup.exe)**.
2. Ábrelo. Windows puede mostrar «Windows protegió su PC», porque el instalador todavía no tiene firma digital. Si lo
   descargaste desde este enlace, pulsa **Más información** y luego **Ejecutar de todas formas**.
3. Sigue los pasos y abre Flux. No necesitas permisos de administrador.

### En iPhone o iPad

1. Abre **[Flux](https://portafolio-alpha-lyart-26.vercel.app/flux/)** en **Safari**.
2. Toca **Compartir** y luego **Agregar a inicio**.
3. Abre Flux desde el icono nuevo **antes** de conectar tus claves: lo que guardes en Safari no pasa al icono.

### En Android

1. Abre **[Flux](https://portafolio-alpha-lyart-26.vercel.app/flux/)** en **Chrome**.
2. Abre el menú de tres puntos y toca **Agregar a pantalla principal** o **Instalar app**.
3. Abre Flux desde el icono nuevo.

## 2. Conecta una IA

Con una basta. Cada persona usa su propia clave: es como una contraseña, así que no la compartas.

### Gratuitas

| IA | Cómo obtener la clave |
|---|---|
| **Gemini** (recomendada) | Entra en [Google AI Studio](https://aistudio.google.com/apikey) con tu cuenta de Google, crea una clave y cópiala. No actives la facturación |
| **Mistral** | Crea una cuenta en [su consola](https://console.mistral.ai/api-keys), elige el plan gratuito **Experiment**, verifica tu teléfono y crea una clave |
| **Groq** | Entra en [su consola](https://console.groq.com/keys) y crea una clave |
| **OpenRouter** | Crea una cuenta en [OpenRouter](https://openrouter.ai/settings/keys), sin comprar créditos, y crea una clave |

Pega la clave en **Guía de conexión** y pulsa **Guardar**. Flux comprueba que funcione. Si conectas dos o más, pasa a otra
cuando una se agota.

### De pago: Claude

1. Crea una cuenta en [Claude Console](https://platform.claude.com/). Es distinta de la de claude.ai.
2. Agrega saldo en la sección de facturación y ponte un límite de gasto. Se cobra por uso.
3. [Crea una clave](https://platform.claude.com/settings/keys), pégala en la guía de Flux y pulsa **Guardar**.
4. Elige un modelo de Claude en el selector que está debajo del mensaje.

### En tu propio equipo: Ollama (solo en el computador)

1. Descarga [Ollama](https://ollama.com/download), instálalo y ábrelo.
2. Abre PowerShell y ejecuta `ollama pull qwen3:1.7b` (1,4 GB).
3. En la guía de Flux, pulsa **Usar qwen3:1.7b**.

Es privado y funciona sin internet, pero usa cerca de 2 GB de RAM. Con 8 GB de RAM el equipo se pone lento.

## 3. Conecta la memoria

**En el computador:** instala [Obsidian](https://obsidian.md/download). Flux lo detecta solo y guarda los recuerdos en la
nota `Flux/Memoria` de tu bóveda; si no tienes una, la crea.

**En el celular:** no hay que conectar nada; los recuerdos quedan en el dispositivo. Para llevarlos a Obsidian, instala su
app y usa **Copiar a Obsidian** en Ajustes. Los recuerdos del celular y del computador son independientes.

Para probarla, escribe «recuerda que prefiero respuestas cortas» y permite la acción.

## 4. Elige cuál usar

El selector está debajo del mensaje. **Automático** usa solo las gratuitas. Claude y Ollama se usan únicamente si las eliges.

## Qué cambia en el celular

| | Computador | Celular y tablet |
|---|---|---|
| Chat, historial y memoria | Sí | Sí |
| IA gratuitas y Claude | Sí | Sí |
| FluxCode (editar proyectos) | Sí | No |
| Ollama | Sí | No |
| Claves | Administrador de credenciales de Windows | En el navegador del dispositivo |

## Privacidad

- Fluxa no recibe tus chats ni tus claves: Flux habla directamente con la IA que elijas.
- En los planes gratuitos, el proveedor puede usar lo que escribes para mejorar o entrenar sus modelos. No compartas datos
  confidenciales.
- En el celular, si borras los datos del navegador o quitas la app, se borran los chats y las claves. No conectes Flux en un
  dispositivo prestado.

## Si algo falla

| Qué ves | Qué hacer |
|---|---|
| «no aceptó la clave» | Copia la clave otra vez, completa y sin espacios |
| «llegó a su límite gratuito» | Espera o conecta otra IA gratuita |
| No aparece Ollama | Ábrelo y comprueba que descargaste un modelo |
| La ventana de Flux sale en blanco | Instala [Microsoft Edge WebView2](https://developer.microsoft.com/microsoft-edge/webview2/) |
| Quieres desinstalarla | Configuración de Windows > Aplicaciones > Flux. Tus chats quedan en `%LOCALAPPDATA%\Flux`; bórralos si quieres |
