# Nova — arquitectura modular

Documentación de la capa `nova/`, que añade memoria persistente, recuperación
tras reinicio, control del equipo, automatización del navegador, credenciales
seguras, informes, reconocimiento facial y una API local **sin modificar el
comportamiento anterior de Nova**.

El asistente original (voz por Gemini Live, interfaz PyQt6, 29 herramientas,
dashboard móvil y portal ByteNova) sigue funcionando exactamente igual. Ver
`readme.md` para el proyecto base.

---

## Índice

1. [Principio de diseño](#principio-de-diseño)
2. [Arranque rápido](#arranque-rápido)
3. [Estructura](#estructura)
4. [Cómo se integra sin romper nada](#cómo-se-integra-sin-romper-nada)
5. [Los subsistemas](#los-subsistemas)
6. [Herramientas nuevas](#herramientas-nuevas)
7. [Configuración](#configuración)
8. [Base de datos](#base-de-datos)
9. [Seguridad](#seguridad)
10. [Registros](#registros)
11. [Tests](#tests)
12. [Diagnóstico](#diagnóstico)
13. [Reversión](#reversión)

---

## Lo que se ha agregado desde entonces

| Pieza | Qué es | Dónde se lee más |
|---|---|---|
| **NovaCode** | Agente de programación en la terminal, sobre modelos locales (Ollama) con Gemini de respaldo. Protocolo de texto, permisos declarativos, compactación de contexto, instrucciones por proyecto | [`nova/novacode/README.md`](nova/novacode/README.md), [`PROJECT_STATUS.md`](PROJECT_STATUS.md), [`docs/`](docs/) |
| **Self-healing** | 23 sondas, score de salud, diagnóstico por reglas, reparaciones tipadas con respaldo y rollback, circuit breaker y dashboard | [`nova/healing/README.md`](nova/healing/README.md) |
| **Nova Designer** | Describes un objeto y Nova genera conceptos, la malla 3D, la abre en Blender y exporta el STL | [`nova/designer/README.md`](nova/designer/README.md) |
| **Programación avanzada** | Índice semántico de proyectos, modelo especializado para código sin desplazar al general, ciclo de código versionado y capa Git segura | `nova/code/`, `nova/vcs/` |
| **Memoria en Obsidian** | El vault es la fuente de verdad (una nota por recuerdo, editable a mano); respaldo automático a un repo privado aparte; la herramienta `search_memory` alcanza lo que no cabe en el prompt | `nova/memory/obsidian.py`, `scripts/sync_vault.sh`, `scripts/migrate_memory_to_obsidian.py` |
| **Olvidar** | La tool `forget_memory` (también sobre el vault: mueve a `Papelera/`), una lista de temas vetados que ni el vault ni el JSON vuelven a guardar, y `scripts/purgar_tema.py` | `nova/memory/`, `memory/veto.py` |
| **Nova en el teléfono** | App Android + `phone_bridge.py` (puente por red local, con su propio token) | [`nova-phone/README.md`](nova-phone/README.md) |
| **Privacidad** | Datos personales fuera del código (`config/perfil.json`, no versionado) | `config/perfil.example.json` |

Cómo instalar todo en otro equipo: [`INSTALAR.md`](INSTALAR.md).

---

## Principio de diseño

**Ningún fallo de `nova/` puede tumbar a Nova.**

Es la regla que explica casi todas las decisiones del código: los imports
pesados son perezosos, cada subsistema degrada a un modo reducido en lugar de
propagar excepciones, y los cinco puntos de contacto con `main.py` están
envueltos en `try/except`.

Comprobación práctica: renombra la carpeta `nova/` y arranca. Nova funciona
con sus 29 herramientas de siempre y avisa por consola de lo que falta. Hay
un test que lo verifica en cada ejecución de la suite.

---

## Instalar en una máquina nueva

> **Guía completa paso a paso** (Nova + NovaCode + Designer + app del teléfono, permisos de macOS y cómo llevarte tu memoria): [`INSTALAR.md`](INSTALAR.md). Lo de abajo es el resumen.

```bash
git clone https://github.com/DuvanP11/Asistente-de-IA-local-gratuita.git
cd Asistente-de-IA-local-gratuita
./start_nova.sh --setup     # Windows: start_nova.bat --setup
./start_nova.sh
```

`--setup` crea el entorno virtual, instala las dependencias, baja Chromium,
crea el `.env` y las carpetas de trabajo, ofrece descargar el modelo de
Ollama y termina ejecutando los tests para comprobar que todo quedó bien.

**Lo único que hace falta aparte** es la clave de Gemini, que la voz necesita.
Nova la pide en una ventana la primera vez; se consigue gratis en
[aistudio.google.com/apikey](https://aistudio.google.com/apikey).

Y si quieres el cerebro local, instala [Ollama](https://ollama.com/download)
antes de `--setup` — el script se encarga de descargar el modelo. Sin Ollama,
Nova funciona igual: el razonamiento de texto va por Gemini.

### Qué NO viaja en el repositorio

Por diseño (está en `.gitignore`), y qué pasa con cada cosa:

| Falta | Consecuencia |
|---|---|
| `config/api_keys.json` | Nova pide la clave al arrancar |
| `memory/long_term.json` | Empieza sin recuerdos y los va creando |
| `data/` | Base de datos y rostros vacíos; se crean solos |
| `.env` | `--setup` lo crea desde `.env.example` |
| `.venv/` | `--setup` lo crea |
| `wake_model/` | El wake listener por voz no funciona hasta bajarlo |

Si quieres **llevarte tu memoria y tus caras** de una máquina a otra, copia a
mano `config/api_keys.json`, `memory/long_term.json` y la carpeta `data/`.

### Otros modos

```bash
./start_nova.sh --check     # diagnóstico, no arranca nada
./start_nova.sh --test      # los tests
```

---

## Estructura

```
nova/
├── settings.py        Configuración desde .env, con valores por defecto
├── logging_setup.py   4 canales con rotación + captura de fallos en hilos
├── security.py        Validación de rutas, lista negra, redacción de secretos
├── integration.py     Cableado con main.py (toda la lógica vive aquí)
│
├── brain/             Cerebro de texto
│   ├── ollama_client.py   Cliente HTTP: reintentos, streaming, embeddings
│   └── router.py          Decide ollama | gemini según disponibilidad
│
├── persistence/       Estado que sobrevive al reinicio
│   ├── db.py              SQLite WAL, conexión por hilo, migraciones
│   ├── state_store.py     Estado vivo con autoguardado y checkpoints
│   └── session.py         Sesiones recuperables, tareas, temporales
│
├── memory/            Memoria
│   ├── semantic.py        ChromaDB → SQLite+FTS5 → apagada (en cascada)
│   └── bridge.py          Compatibilidad con memory/memory_manager.py
│
├── computer/          Control del equipo
│   └── executor.py        Shell, Python, archivos, apps — con guardas
│
├── browser/           Navegador
│   ├── manager.py         Playwright persistente y reutilizado
│   └── tasks.py           WhatsApp Web, Gmail, descargas, subidas
│
├── credentials/       Credenciales
│   └── vault.py           Bitwarden → llavero → preguntar; caché en RAM
│
├── vision/            Reconocimiento facial
│   ├── engines.py         Adaptador InsightFace / DeepFace (ArcFace)
│   ├── faces.py           Comparar, registrar, buscar; base persistente
│   └── camera.py          Webcam en dos hilos, eventos, reconexión
│
├── workflows/         Flujos compuestos
│   ├── code_loop.py       Escribir → ejecutar → corregir (3 intentos)
│   └── reports.py         PDF, DOCX, gráficos
│
├── vcs/               Capa Git segura (la única que toca el repositorio)
├── code/              Índice semántico de proyectos para buscar código
├── designer/          Diseño 3D conversacional (ver nova/designer/README.md)
├── healing/           Autodiagnóstico y reparación (ver nova/healing/README.md)
├── novacode/          Agente de programación en la terminal (ver su README)
│
└── api/               Fachada y API
    ├── facade.py          Punto de entrada único: get_nova()
    ├── tools.py           Las 9 herramientas nuevas
    └── server.py          API HTTP local (apagada por defecto)
```

Datos generados (todos ignorados por git):

```
data/       nova.db (SQLite), chroma/ (vectores), faces/ (fotos por persona)
logs/       app.log, browser.log, interpreter.log, memory.log, vision.log
workspace/  scripts, descargas e informes generados
browser_profiles/  sesiones del navegador de Nova
```

El modelo facial (~280 MB) vive fuera del proyecto, en
`~/.insightface/models/`, y se descarga solo la primera vez.

---

## Cómo se integra sin romper nada

`main.py` recibió **86 líneas añadidas y 2 modificadas**. Nada más.

| # | Dónde | Qué hace | Si falla |
|---|---|---|---|
| 1 | Tras `TOOL_DECLARATIONS` | `import nova.integration as _nova` | `_nova = None`, todo sigue igual |
| 2 | `_build_config()` | Añade las tools nuevas y el aviso de recuperación | Se usa `TOOL_DECLARATIONS` tal cual |
| 3 | `_execute_tool()` | Despacha las tools `nova_*` | Devuelve `None` y sigue el flujo viejo |
| 4 | `_receive_audio()` | Guarda cada turno de la conversación | Se registra en el log y ya |
| 5 | `main()` | Instala al arrancar, cierra ordenadamente al salir | Nova arranca en modo clásico |

Las dos líneas modificadas:

```python
# antes
tools=[{"function_declarations": TOOL_DECLARATIONS}],
# después — `tools_decl` es TOOL_DECLARATIONS si la extensión falla
tools=[{"function_declarations": tools_decl}],

# antes
ui.root.mainloop()
# después — para poder cerrar limpiamente
try:
    ui.root.mainloop()
finally:
    ...
```

`ui.py` recibió dos métodos nuevos (`ask_confirmation`, `ask_credential`) y
un puente para ejecutarlos en el hilo de Qt. Ninguno se invoca desde el flujo
anterior.

### Compatibilidad de la memoria

`nova/memory/bridge.py` **reexporta** las funciones de
`memory/memory_manager.py` — no las reimplementa. `load_memory` y
`save_memory` son literalmente el mismo objeto función; hay un test que lo
comprueba con `is`. Lo único que cambia es que `update_memory` indexa además
en la memoria semántica, después de haber guardado.

---

## Los subsistemas

### Cerebro (`brain/`)

La **voz sigue en Gemini Live**: Ollama no genera audio en tiempo real, y
sustituirlo por Whisper + TTS local subiría la latencia de ~0,8 s a varios
segundos. Lo que pasa a ser local es el razonamiento en texto: planificar,
programar, resumir, clasificar.

```python
from nova import get_nova
nova = get_nova()

nova.think("resume esto en tres líneas: …")     # Ollama si está, Gemini si no
nova.brain.think_json("extrae los datos", schema_hint="{nombre, fecha}")
for trozo in nova.brain.think_stream("escribe un correo"):
    print(trozo, end="")
```

`NOVA_LLM_BACKEND=auto` (defecto) usa Ollama cuando responde y Gemini cuando
no. Los bloques `<think>…</think>` de qwen3 se filtran, también en streaming.

### Persistencia (`persistence/`)

El estado vive en RAM y se vuelca a SQLite cada 5 segundos **solo si cambió
algo**. Los cambios importantes se escriben en el acto.

```python
nova.state.set("tarea_actual", {"paso": 3}, important=True)   # escribe ya
nova.checkpoint("antes de la parte arriesgada")
```

Guardar sincrónicamente en cada `set` metería E/S de disco en la ruta del
audio, que es exactamente como se producen los cortes de voz.

### Recuperación de sesión

Al arrancar, si la sesión anterior no cerró bien y tenía trabajo a medias,
Nova lo menciona **con sus palabras** — no sale un cuadro de diálogo. El
texto de recuperación se inyecta en el prompt del sistema y ella decide cómo
decirlo.

Una sesión se ofrece solo si: no cerró bien, tiene menos de 12 horas, y
tiene tareas pendientes o conversación. Si no cumple las tres, se archiva
sola sin molestar.

### Memoria (`memory/`)

Dos capas que no compiten:

| | Estructurada (la de siempre) | Semántica (nueva) |
|---|---|---|
| Dónde | `memory/long_term.json` | ChromaDB o SQLite |
| Tamaño | 2200 caracteres | sin límite |
| Va al prompt | siempre, entera | solo lo que se recupere |
| Para | datos cortos y permanentes | conversaciones, tareas, contexto |

Verificado: ChromaDB y el respaldo SQLite devuelven el mismo ranking, así que
desinstalar `chromadb` no degrada los resultados.

### Control del equipo (`computer/`)

```python
nova.run("ls -la ~/Downloads")           # con guardas y timeout
nova.python("print(2**100)")             # en un subproceso, no con exec()
nova.computer.write_file(ruta, texto)    # muestra diff y hace .bak
```

Open Interpreter es opcional (`INTERPRETER_BACKEND=open-interpreter`). El
motor por defecto es nativo porque OI arrastra dependencias que chocan con
las del proyecto y porque la política de confirmación tiene que ser nuestra.

### Navegador (`browser/`)

Perfil **propio**, separado del Chrome del usuario: Chrome no admite dos
procesos sobre el mismo `user-data-dir`. Las sesiones (WhatsApp, Gmail)
persisten entre reinicios igual.

```python
b = nova.browser()
b.goto("gmail")
b.download("a.descarga")          # espera de verdad a que el archivo llegue
b.upload("input[type=file]", "informe.pdf")
```

`actions/browser_control.py` sigue intacto y sigue siendo el que atiende la
herramienta `browser_control` de la voz, con el perfil real del usuario.

### Credenciales (`credentials/`)

Bitwarden → llavero del sistema → preguntar al usuario. La caché vive en RAM
con TTL de 15 minutos y se borra al salir. `Credential.__repr__` nunca
muestra el secreto, para que un traceback no lo filtre.

```bash
export BW_SESSION=$(bw unlock --raw)   # y ENABLE_BITWARDEN=true
```

### Visión (`vision/`)

Reconocimiento facial **ArcFace**, todo en el equipo. Ninguna imagen sale de
aquí; lo único que viaja por red es la descarga del modelo la primera vez.

```python
from nova.vision import compare_faces, register_person, search_face

compare_faces("foto1.jpg", "foto2.jpg")
# {'same_person': True, 'confidence': 97.4, 'distance': 0.0333, 'model': 'ArcFace'}

register_person("duvan", ["a.jpg", "b.jpg", "c.jpg"])   # varias fotos: mejor
search_face("quien_es_este.jpg")
```

Por voz, la herramienta `nova_vision`: *"¿quién está delante?"*, *"memoriza
mi cara"*, *"¿son la misma persona estas dos fotos?"*.

**Por qué InsightFace y no DeepFace.** El pliego pedía DeepFace con ArcFace.
DeepFace ejecuta ArcFace sobre TensorFlow, y **TensorFlow no publica ruedas
para Python 3.14** — `pip install tensorflow` responde `from versions: none`.
Bajar de versión de Python rompería el resto del proyecto.

La solución fue separar el **modelo** del **runtime**: `engines.py` define una
interfaz con dos implementaciones, InsightFace (ArcFace sobre onnxruntime) y
DeepFace (ArcFace sobre TensorFlow). Las dos ejecutan ArcFace, que es lo que
se pedía; cambia quién lo ejecuta. Con `VISION_ENGINE=auto` se usa el que
haya, y en un Python ≤ 3.13 con TensorFlow, DeepFace entra sin tocar código.

**El umbral está medido, no copiado.** 0.40 de similitud coseno, en este mismo
equipo con `w600k_r50`:

| | Rango |
|---|---|
| Misma persona (brillo, escala, giro 10°, espejo, JPEG 30, desenfoque) | 0.930 – 0.979 |
| Personas distintas (11 pares) | −0.096 – 0.151 |

**`confidence` no es la similitud en porcentaje.** Es la confianza en el
veredicto: 50 % justo en el umbral (decisión dudosa), 100 % en los extremos.
Decir "45 % de confianza en que sí es la misma persona" describe una duda
real; soltar la similitud cruda, no.

### Webcam

Dos hilos, no uno: **captura** lee todo lo que da la cámara y guarda solo el
último fotograma; **análisis** lo mira 2 veces por segundo. Con un solo hilo,
el búfer del driver se llena mientras se reconoce (~150 ms) y Nova acabaría
identificando a quien pasó hace diez segundos.

Eventos: persona reconocida, persona desconocida, persona que se va, cámara
desconectada, cámara recuperada. Se guardan en SQLite y se pueden escuchar:

```python
import nova.integration as nova_int
nova_int.watch_camera(speak=jarvis.speak, ui=ui)   # Nova saluda al reconocerte
```

No se enciende sola al arrancar. Una cámara encendida sin que nadie la haya
pedido no es una función.

**Privacidad:** no se graba vídeo; en RAM vive un único fotograma. Las
capturas a disco requieren `SAVE_SNAPSHOTS=true` y solo guardan el instante
del evento.

En macOS hay que autorizar la cámara para la aplicación desde la que lanzas
Nova, en *Ajustes → Privacidad y seguridad → Cámara*.

### API local (`api/server.py`)

Apagada por defecto. `ENABLE_API=true` la levanta en `127.0.0.1:8756`.

| Endpoint | Qué hace |
|---|---|
| `GET /health` | Sonda de vida (sin token) |
| `POST /chat` | Conversación con memoria |
| `POST /execute` | Comando o Python, con las guardas de siempre |
| `POST /browser/open` | Abrir una URL, opcionalmente leerla |
| `POST /vision/compare` | ¿Misma persona? |
| `POST /vision/register` | Registrar a alguien (fotos o cámara) |
| `GET /vision/current-person` | ¿Quién está delante? |
| `GET /memory/search` | Buscar en la memoria semántica |
| `GET /status`, `/docs` | Diagnóstico y documentación interactiva |

```bash
TOKEN=$(cat data/api_token.txt)
curl -H "X-Nova-Token: $TOKEN" localhost:8756/vision/current-person
```

Seguridad: solo escucha en localhost (se **fuerza** aunque configures otra
cosa — `/execute` ejecuta comandos, y publicarlo en el wifi daría acceso al
equipo a cualquiera), token comparado con `secrets.compare_digest`, y las
acciones que pedirían confirmación se rechazan: al otro lado de HTTP no hay
nadie a quien preguntar.

### Código e informes (`workflows/`)

```python
r = nova.code.run("cuenta las líneas de cada .py y hazme un ranking",
                  save_to="analisis.py")
print(r.summary())          # incluye cuántos intentos hicieron falta

nova.reports.pdf("Informe", [{"heading": "Resumen", "text": "…"}])
nova.reports.chart({"Ene": 120, "Feb": 95}, kind="bar")
```

El ciclo corta antes de agotar los 3 intentos si el modelo devuelve el mismo
código dos veces: repetirlo daría exactamente el mismo error.

---

## Herramientas nuevas

Nueve, todas con prefijo `nova_` para que no puedan chocar con las 29
existentes. Total: **38**.

| Herramienta | Para qué |
|---|---|
| `nova_recall` | Buscar en la memoria semántica por significado |
| `nova_note` | Guardar una observación sin límite de tamaño |
| `nova_shell` | Ejecutar un comando con guardas |
| `nova_code` | Escribir, ejecutar y corregir un script |
| `nova_browser` | Navegar, leer, WhatsApp, Gmail |
| `nova_report` | Generar PDF o DOCX |
| `nova_credential` | Obtener una credencial (nunca la dice en voz alta) |
| `nova_status` | Diagnóstico de los sistemas internos |
| `nova_vision` | Reconocer, comparar y registrar caras |

---

## Configuración

Todo en `.env` (copia `.env.example`). Un `.env` vacío funciona: cada opción
tiene un valor por defecto sensato.

Las más útiles:

| Variable | Defecto | Qué hace |
|---|---|---|
| `OLLAMA_MODEL` | `qwen3:14b` | Modelo de razonamiento |
| `NOVA_LLM_BACKEND` | `auto` | `auto` / `ollama` / `gemini` |
| `ENABLE_*` | `true` | Apagar capacidades sueltas |
| `ENABLE_VISION` | `true` | Reconocimiento facial |
| `ENABLE_API` | `false` | API HTTP local (abre un puerto) |
| `FACE_THRESHOLD` | `0.40` | Umbral de "es la misma persona" |
| `SAVE_SNAPSHOTS` | `false` | Guardar capturas de los eventos |
| `AUTOSAVE_INTERVAL` | `5` | Segundos entre volcados |
| `MAX_FIX_ATTEMPTS` | `3` | Intentos de autocorrección |
| `REQUIRE_CONFIRM_DANGEROUS` | `true` | Preguntar antes de lo peligroso |
| `ALLOW_OUTSIDE_PROJECT` | `false` | Salir de las carpetas de trabajo |
| `VECTOR_BACKEND` | `auto` | `chroma` / `sqlite` / `off` |

La clave de Gemini **no** va en `.env`: sigue en `config/api_keys.json`, que
es donde la escribe el asistente de configuración de la interfaz.

---

## Base de datos

`data/nova.db`, SQLite en modo WAL, con migraciones versionadas que se
aplican solas al arrancar. Esquema actual: **v4**.

| Tabla | Contenido |
|---|---|
| `kv_state` | Estado vivo (clave → JSON) |
| `sessions` | Sesiones: activa, cerrada, abandonada |
| `messages` | Conversación por sesión |
| `checkpoints` | Fotos del estado (se podan a las 50 por sesión) |
| `tasks` | Tareas con progreso y paso actual |
| `temp_files` | Temporales rastreados, con caducidad |
| `semantic_memory` + `semantic_fts` | Memoria semántica de respaldo |
| `face_people`, `face_embeddings` | Personas y sus vectores ArcFace |
| `face_events` | Qué vio la cámara y cuándo |

Decisiones: **una conexión por hilo** (compartirla corrompe el archivo bajo
escritura concurrente, y Nova tiene mic, Qt, uvicorn y la cola de tareas a la
vez), **WAL** (el dashboard lee mientras el hilo principal escribe) y
**`busy_timeout` de 5 s** (esperar en lugar de fallar).

Para añadir una migración: añade el SQL al final de `MIGRATIONS` en
`nova/persistence/db.py` y sube `SCHEMA_VERSION`. Nunca edites una migración
ya publicada.

---

## Seguridad

**Comandos.** Lista negra que se niega siempre (`rm -rf /`, `mkfs`, `dd` sobre
un disco, fork bombs, `curl | sh`, formateos) y lista gris que pide
confirmación (`sudo`, borrado recursivo, `pip install`, `kill`, `crontab`).

**Rutas.** Nova trabaja en el proyecto, el workspace, Escritorio, Descargas y
Documentos. Los `..` y los symlinks se resuelven **antes** de validar; si no,
`proyecto/../../.ssh/id_rsa` pasaría cualquier comprobación textual.
`/System`, `/usr/bin` y equivalentes están vetados incluso con confirmación.

**Borrado.** De a un archivo, a la papelera, con confirmación. El borrado
masivo y el de carpetas no existen en la API: no es que estén bloqueados, es
que no hay forma de invocarlos.

**Secretos.** `redact()` tapa claves de API, tokens y contraseñas antes de
que lleguen a cualquier log.

**Confirmación.** Sin canal para preguntar, lo peligroso se **niega**. Nunca
se asume un sí.

---

## Registros

`logs/`, un archivo por canal, rotación a los 5 MB con 5 históricos:

| Archivo | Qué registra |
|---|---|
| `app.log` | Ciclo de vida, persistencia, cerebro, fachada |
| `browser.log` | Playwright |
| `interpreter.log` | Comandos y ejecución de código (alias: `computer`) |
| `vision.log` | Cámara y reconocimiento facial |
| `memory.log` | Memoria semántica |

Se instala además un `excepthook` global que captura las excepciones no
manejadas **de los hilos**. Antes, un fallo en un hilo daemon lo mataba en
silencio y Nova quedaba a medio funcionar sin ninguna señal.

---

## Tests

```bash
./start_nova.sh --test
# o
python -m pytest tests/ -v
```

**147 tests**, sin necesidad de Ollama, cámara ni red (el modelo de lenguaje se
sustituye por dobles; los de visión usan las imágenes de ejemplo de
InsightFace y se saltan solos si no está instalado).

- `test_regression.py` — que no se rompió nada: las 29 herramientas siguen
  declaradas y con su rama de ejecución, las firmas de `memory_manager` no
  cambiaron, `main.py` arranca sin el paquete `nova/`, `JarvisUI` conserva
  sus métodos.
- `test_nova_core.py` — configuración, SQLite, estado, sesiones, seguridad,
  memoria semántica.
- `test_nova_modules.py` — ejecutor, credenciales, cerebro, ciclo de código,
  informes, fachada.
- `test_nova_vision.py` — motor ArcFace, comparación, base de rostros,
  cámara y la API local (con un servidor real en un puerto libre: probar los
  handlers a mano no comprobaría ni la autenticación ni el enrutado, que es
  justo donde apareció el bug de las anotaciones).

Si un test de regresión falla, el trabajo modular está rompiendo a Nova. Se
revierte; no se "arregla el test".

---

## Diagnóstico

```bash
./start_nova.sh --check
```

O desde Python, o pidiéndoselo a Nova en voz alta (herramienta `nova_status`):

```python
from nova import get_nova
print(get_nova().doctor())
```

Muestra qué modelo se está usando, si Ollama responde y tiene el modelo, el
backend de memoria y cuántos documentos hay, si el autoguardado corre, y si
falta el canal de confirmación.

---

## Reversión

Cada etapa es un commit independiente:

```bash
git log --oneline
git revert <commit>          # deshacer una etapa suelta
git checkout <commit> -- main.py ui.py   # volver solo los archivos tocados
```

Para desactivar sin revertir nada, en `.env`:

```bash
ENABLE_MEMORY=false
ENABLE_COMPUTER_CONTROL=false
ENABLE_BROWSER=false
ENABLE_OLLAMA=false
ENABLE_VISION=false
ENABLE_API=false
NOVA_LLM_BACKEND=gemini
```

Y para quitarlo del todo: renombra la carpeta `nova/`. Nova arranca en modo
clásico con sus 29 herramientas.

Hay además un respaldo completo previo a la integración en
`~/Downloads/nova_backup_<fecha>/`.
