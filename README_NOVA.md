# Nova — arquitectura modular

Documentación de la capa `nova/`, que añade memoria persistente, recuperación
tras reinicio, control del equipo, automatización del navegador, credenciales
seguras e informes **sin modificar el comportamiento anterior de Nova**.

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

## Arranque rápido

```bash
# macOS / Linux
./start_nova.sh --setup     # instala dependencias (una sola vez)
./start_nova.sh             # arranca
./start_nova.sh --check     # solo diagnostica
./start_nova.sh --test      # ejecuta los tests

# Windows
start_nova.bat --setup
start_nova.bat
```

Para el cerebro local:

```bash
# https://ollama.com/download
ollama pull qwen3:14b          # ~9 GB, el modelo de razonamiento
ollama pull nomic-embed-text   # ~275 MB, para la memoria semántica
```

Sin Ollama, Nova funciona igual: el razonamiento de texto va por Gemini.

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
├── workflows/         Flujos compuestos
│   ├── code_loop.py       Escribir → ejecutar → corregir (3 intentos)
│   └── reports.py         PDF, DOCX, gráficos
│
└── api/               Fachada
    ├── facade.py          Punto de entrada único: get_nova()
    └── tools.py           Las 8 herramientas nuevas
```

Datos generados (todos ignorados por git):

```
data/       nova.db (SQLite) y chroma/ (vectores)
logs/       app.log, browser.log, interpreter.log, memory.log
workspace/  scripts, descargas e informes generados
browser_profiles/  sesiones del navegador de Nova
```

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

Ocho, todas con prefijo `nova_` para que no puedan chocar con las 29
existentes. Total: **37**.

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
aplican solas al arrancar. Esquema actual: **v3**.

| Tabla | Contenido |
|---|---|
| `kv_state` | Estado vivo (clave → JSON) |
| `sessions` | Sesiones: activa, cerrada, abandonada |
| `messages` | Conversación por sesión |
| `checkpoints` | Fotos del estado (se podan a las 50 por sesión) |
| `tasks` | Tareas con progreso y paso actual |
| `temp_files` | Temporales rastreados, con caducidad |
| `semantic_memory` + `semantic_fts` | Memoria semántica de respaldo |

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
| `interpreter.log` | Comandos y ejecución de código |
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

**109 tests**, sin necesidad de Ollama ni de red (el modelo se sustituye por
dobles).

- `test_regression.py` — que no se rompió nada: las 29 herramientas siguen
  declaradas y con su rama de ejecución, las firmas de `memory_manager` no
  cambiaron, `main.py` arranca sin el paquete `nova/`, `JarvisUI` conserva
  sus métodos.
- `test_nova_core.py` — configuración, SQLite, estado, sesiones, seguridad,
  memoria semántica.
- `test_nova_modules.py` — ejecutor, credenciales, cerebro, ciclo de código,
  informes, fachada.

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
NOVA_LLM_BACKEND=gemini
```

Y para quitarlo del todo: renombra la carpeta `nova/`. Nova arranca en modo
clásico con sus 29 herramientas.

Hay además un respaldo completo previo a la integración en
`~/Downloads/nova_backup_<fecha>/`.
