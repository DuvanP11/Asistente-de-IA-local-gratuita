# Instalar Flux y FluxCode en otro computador

Guía paso a paso para montar todo en un equipo nuevo. Está escrita para **macOS**
(donde se ha desarrollado y probado). Al final hay notas para Windows y Linux.

Qué vas a tener al terminar:

| Pieza | Para qué sirve | ¿Obligatoria? |
|---|---|---|
| **Flux** | Asistente por voz con memoria, visión, control del equipo y API local | Sí |
| **FluxCode** | Agente de programación en la terminal (como Claude Code, sobre modelos locales) | Sí, es el objetivo de esta guía |
| **Flux Designer** | Diseño 3D por voz (conceptos → malla → Blender → STL) | Opcional (~7 GB) |
| **Flux en el teléfono** | App Android que ejecuta acciones (llamar, música, calendario…) | Opcional |
| **Self-healing** | Autodiagnóstico y reparación de Flux (viene incluido, sin instalar nada) | Incluido |

---

## 1. Requisitos

| Qué | Detalle |
|---|---|
| Sistema | macOS reciente. Desarrollado y probado en un Mac con Apple Silicon |
| Memoria | **16 GB de RAM** para el modelo principal (`qwen3:14b` ocupa 9,3 GB) |
| Disco | ~**25 GB libres**: modelos de Ollama ≈ 19 GB + entorno de Python ≈ 1,5 GB (+7 GB si instalas el Designer) |
| Python | **3.11 o superior** (`start_flux.sh` lo exige). Probado con 3.14.6 |
| Git | `git --version`. Si no está, macOS ofrece instalar las herramientas de línea de comandos |
| Ollama | El cerebro local. [ollama.com/download](https://ollama.com/download) |
| Internet | Para descargar dependencias y modelos. Después Flux funciona casi todo en local |
| Clave de Gemini | Gratis, para la **voz** en tiempo real: [aistudio.google.com/apikey](https://aistudio.google.com/apikey) |

Comprobar lo que ya tienes:

```bash
python3 --version     # 3.11 o superior
git --version
ollama --version      # o abre Ollama.app una vez
```

Si falta Python: `brew install python` (con [Homebrew](https://brew.sh)) o el instalador de [python.org](https://www.python.org/downloads/).

---

## 2. Traer el repositorio

El repositorio es **privado**, así que el equipo nuevo necesita acceso a tu cuenta de GitHub.

**Opción A — con la CLI de GitHub (la más simple):**

```bash
brew install gh
gh auth login                       # elige GitHub.com → HTTPS → "Login with a web browser"
gh repo clone DuvanP11/Asistente-de-IA-local-gratuita
cd Asistente-de-IA-local-gratuita
```

**Opción B — con SSH:** agrega la llave pública del equipo nuevo en GitHub → Settings → SSH keys y luego:

```bash
git clone git@github.com:DuvanP11/Asistente-de-IA-local-gratuita.git
cd Asistente-de-IA-local-gratuita
```

**Opción C — sin Git:** en GitHub, botón verde **Code → Download ZIP**, descomprímelo y entra a la carpeta. (Funciona, pero no podrás hacer `git pull` para actualizar.)

> Desde aquí, **todos los comandos se ejecutan dentro de la carpeta del proyecto**.

---

## 3. Instalar Flux

```bash
./start_flux.sh --setup
```

Ese único comando hace todo esto (puedes verlo en el script):

1. Crea el entorno virtual `.venv` con el Python del sistema.
2. Instala las dependencias de `requirements.txt`.
3. Descarga Chromium para Playwright (si falla, solo se desactiva el navegador).
4. Crea `.env` desde `.env.example` y las carpetas de trabajo (`data/`, `logs/`, `workspace/`…).
5. Si Ollama está instalado, lo arranca y **te pregunta** si baja el modelo principal (9 GB).
6. Corre las pruebas al final para confirmar que todo quedó bien.

Si Ollama aún no está instalado, instálalo **antes** de `--setup` y el script lo aprovecha.

### Modelos de Ollama

Descárgalos una vez (el `--setup` solo ofrece el primero). Cada uno tiene su función:

```bash
ollama pull qwen3:14b            # 9,3 GB — el cerebro de Flux (OLLAMA_MODEL)
ollama pull nomic-embed-text     # 0,3 GB — memoria semántica
ollama pull qwen2.5-coder:7b     # 4,7 GB — FluxCode y el modelo de programación (OLLAMA_CODE_MODEL)
ollama pull llama3.1             # 4,9 GB — solo el puente del teléfono (sección 8)
```

Mínimo para empezar con FluxCode: `qwen2.5-coder:7b`. Si tu equipo tiene menos de 16 GB de RAM,
usa solo ese y `nomic-embed-text`, y deja que Gemini razone el texto de Flux.

Los nombres de los modelos se cambian en `.env` (`OLLAMA_MODEL`, `OLLAMA_CODE_MODEL`, `OLLAMA_EMBED_MODEL`).

### La clave de Gemini

No hace falta editar ningún archivo: la **primera vez que arranques Flux** te la pedirá en una
ventana y la guarda en `config/api_keys.json` (que no se sube a GitHub).
Sin clave, Flux funciona en modo texto/local, pero sin la voz en tiempo real.

---

## 4. Permisos de macOS

macOS pregunta la primera vez que algo los necesita. Se conceden en
**Ajustes del Sistema → Privacidad y seguridad**, a la **app desde la que corres Flux**
(Terminal, iTerm, la app de tu editor…):

| Permiso | Para qué |
|---|---|
| **Micrófono** | La voz y el detector de aplausos |
| **Cámara** | Reconocimiento facial y visión (`start_flux.sh` no la enciende al arrancar) |
| **Accesibilidad** | Controlar el teclado y el ratón (`pyautogui`) |
| **Grabación de pantalla** | Ver y analizar la pantalla |

Si una función "no hace nada", casi siempre es uno de estos cuatro. Tras concederlo, cierra y vuelve a abrir la terminal.

---

## 5. Arrancar y comprobar

```bash
./start_flux.sh --check     # diagnóstico: no arranca nada, solo dice qué falta
./start_flux.sh             # arranca Flux
```

El diagnóstico marca con ✓ lo que está bien y con `!` lo que queda desactivado (no es un error:
Flux está hecha para funcionar en modo reducido). Debe decir que Ollama responde y que el modelo está disponible.

Extras de arranque:

- **Aplauso:** `clap_listener.py` abre Flux al aplaudir dos veces. `python3 clap_listener.py --calibrate` mide tu sala.
- **Palabra clave por voz:** necesita el modelo Vosk en `wake_model/`, que no viaja en el repositorio.

---

## 6. FluxCode (el agente de programación)

FluxCode corre **como proceso aparte** de Flux, en la terminal, y trabaja sobre la carpeta de proyecto donde lo abras.
Usa el entorno `.venv` de esta misma carpeta, así que **no hay nada más que instalar**: solo crear el enlace para llamarlo desde cualquier sitio.

### Instalarlo

```bash
mkdir -p ~/.local/bin
ln -sf "$PWD/fluxcode" ~/.local/bin/fluxcode
```

Comprueba que `~/.local/bin` está en tu `PATH`:

```bash
echo $PATH | tr ':' '\n' | grep local/bin
```

Si no aparece, agrégalo (zsh, que es el predeterminado de macOS) y abre una terminal nueva:

```bash
echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.zshrc
```

### Usarlo

```bash
fluxcode                              # sobre la carpeta actual
fluxcode ~/dev/mi-proyecto            # sobre otro proyecto
fluxcode -p "¿dónde se valida el token?"   # una pregunta y sale
fluxcode -c                           # retoma la última sesión de ese proyecto
fluxcode --auto                       # sin pedir permiso (úsalo con el git limpio)
```

Dentro del REPL, `/help` lista los comandos con barra (`/model` cambia de modelo, `/diff` y `/status` enseñan git, `/revertir` deshace las ediciones de la sesión). Por defecto `leer`, `buscar` y `listar` no preguntan;
`editar`, `escribir` y `ejecutar` sí, enseñando el diff antes de aplicar.

### Configurarlo (opcional)

| Archivo | Alcance |
|---|---|
| `~/.config/novacode/config.json` | Todos tus proyectos |
| `<proyecto>/novacode.json` | Solo ese proyecto |

Ahí se fijan el modelo y las reglas de permisos. Detalle completo, límites de seguridad y las
decisiones de diseño en [`nova/novacode/README.md`](nova/novacode/README.md).
Estado y plan: [`PROJECT_STATUS.md`](PROJECT_STATUS.md) y [`docs/`](docs/).

### Si no arranca

| Mensaje / síntoma | Causa y arreglo |
|---|---|
| `No encuentro el entorno de Flux en …/.venv` | El enlace apunta a una carpeta que se movió, o aún no corriste `./start_flux.sh --setup`. Rehaz el enlace con el `ln -sf` de arriba |
| `command not found: fluxcode` | `~/.local/bin` no está en el `PATH` (ver arriba) |
| Se queda pensando y no responde | Ollama apagado: abre Ollama.app o `ollama serve`. Prueba `curl http://localhost:11434/api/version` |
| El modelo no responde | Comprueba con `ollama list` que `qwen2.5-coder:7b` esté descargado; si no, `ollama pull qwen2.5-coder:7b` |

---

## 7. Flux Designer (opcional, diseño 3D)

Es aditivo: con `ENABLE_DESIGNER=false` Flux funciona igual que sin él. Lo pesado (torch, diffusers, TripoSR)
vive aparte, en `~/.nova-designer`, con su propio intérprete.

```bash
./scripts/install_designer.sh                  # ~7 GB entre modelos y dependencias
grep -A99 'DISEÑO 3D' .env.example >> .env     # agrega su configuración
./start_designer.sh --doctor                   # comprobar
```

Blender se instala aparte desde [blender.org](https://www.blender.org/download/) (probado con 4.5 LTS);
si queda en otro sitio, indica la ruta en `BLENDER_PATH`. Vocabulario de órdenes y etapas:
[`nova/designer/README.md`](nova/designer/README.md).

---

## 8. Flux en el teléfono Android (opcional)

El Mac piensa; el teléfono ejecuta. Código en [`nova-phone/`](nova-phone/), explicación completa en
[`nova-phone/README.md`](nova-phone/README.md). Resumen para montarlo desde cero:

**Requisitos extra:** `ollama pull llama3.1` y un teléfono Android 10 o superior en el **mismo WiFi** que el Mac.

### 8.1 Conseguir el APK

**Camino rápido (recomendado si ya tienes el APK):** copia `app-debug.apk` del equipo viejo
(carpeta `nova-phone/app/build/outputs/apk/debug/`) a este y salta a 8.2. No va en el repositorio.

**Compilarlo aquí:** necesitas JDK 17+, el SDK de Android (plataforma 35 y build-tools 35) y Gradle 8.9+.
Lo más fácil es instalar [Android Studio](https://developer.android.com/studio), que trae los tres. Luego:

```bash
cd nova-phone
./compilar.sh
```

El script detecta JDK, SDK y Gradle, **baja el modelo de voz en español** (~39 MB, no viaja en el repo)
y deja el APK en `nova-phone/app/build/outputs/apk/debug/app-debug.apk`.
Si tus herramientas están en sitios raros: `JAVA_HOME`, `ANDROID_HOME` y `GRADLE` se respetan.

### 8.2 Arrancar el puente y instalar

```bash
./start_phone_bridge.sh
```

Imprime la URL (`http://<ip-del-mac>:8757`) y un **token**; déjalo abierto. Luego, en el teléfono:

1. Abre en su navegador `http://<ip-del-mac>:8757/apk` e instala el APK
   (permite "instalar apps desconocidas"). **O por cable:** activa Depuración por USB y corre `nova-phone/instalar-por-cable.sh`.
2. Abre **Flux**, escribe la URL y el token → **Guardar y probar conexión**.
3. Toca **Dar permisos** (micrófono, contactos, llamadas, calendario) y **Ponerme como asistente del sistema**.

El puente sirve el APK desde `/apk`; si lo guardaste en otra ruta, exporta `NOVA_PHONE_APK=/ruta/al/app-debug.apk`.

---

## 9. Llevarte tu memoria y tus datos del equipo viejo

Flux guarda lo que sabe de ti en un **vault de Obsidian**: una nota Markdown por recuerdo, que también puedes
abrir y editar a mano. Por defecto vive en `~/Documents/Obsidian Vault/Nova/` (`OBSIDIAN_VAULT` y `OBSIDIAN_SUBDIR` en `.env`).
**El vault no viaja en el repositorio de código**: son recuerdos personales (salud, trabajo, relaciones). Si el vault
no está, Flux no se rompe, pero arranca sin recuerdos (cae a `memory/long_term.json`).

### La memoria (vault)

**Opción A — copiar la carpeta (la más simple).** En el equipo viejo copia `~/Documents/Obsidian Vault/Nova/`
(AirDrop, USB o `scp`) y déjala en la **misma ruta** del equipo nuevo antes de arrancar Flux.

**Opción B — un repositorio privado aparte, que Flux mantiene al día solo.** Sirve para llevar la memoria a cualquier
equipo y como respaldo:

```bash
# en el equipo viejo (una vez): crea un repo PRIVADO vacío en GitHub y enlázalo
cd "$HOME/Documents/Obsidian Vault"
git init && git remote add origin git@github.com:TU-USUARIO/nova-vault.git
cd -  && scripts/sync_vault.sh            # primera subida
scripts/sync_vault.sh --status            # qué está respaldado y qué no

# en el equipo nuevo, ANTES de arrancar Flux
git clone git@github.com:TU-USUARIO/nova-vault.git "$HOME/Documents/Obsidian Vault"
```

Con `OBSIDIAN_AUTOSYNC=true` (valor por defecto) Flux sube los cambios sola, agrupándolos cada ~2 minutos.
`sync_vault.sh` **se niega a subir a un repositorio público** y, si no puede comprobar que es privado, tampoco sube.
Mira `--status` de vez en cuando: avisa de las notas que **no** se respaldan (las que excluyes en el `.gitignore` del vault).

En Flux, lo que no cabe en el prompt sigue alcanzable con la herramienta `search_memory`. Lo que Flux olvida
(`forget_memory`) va a `Flux/Papelera/` y se puede rescatar arrastrándolo de vuelta desde Obsidian.

### El resto de datos personales

| Copiar | Qué contiene | Si no lo copias |
|---|---|---|
| `config/` | Claves y credenciales (`api_keys.json`, tokens de Google…), `perfil.json` | Flux pide la clave de Gemini al arrancar |
| `.env` | Tu configuración | `--setup` crea uno desde `.env.example` |
| `data/` | Base de datos de Flux, memoria semántica (Chroma), rostros registrados | Se crea vacía; hay que volver a registrar rostros |
| `config/phone_token.txt` | Token del teléfono | Se genera uno nuevo y hay que reescribirlo en la app |
| `memory/long_term.json` | Memoria de antes del vault (solo respaldo) | Nada: el vault manda |

> **Cuidado:** `config/`, `data/` y el vault tienen datos privados y claves. Muévelos por un canal que controles y
> **nunca los subas a un repositorio público**. No copies `.venv/` (se recrea con `--setup`) ni `browser_profiles/`
> (guarda sesiones de WhatsApp/Gmail y se rehace iniciando sesión de nuevo).

Para los datos personales del generador de mensajes, copia `config/perfil.example.json` a
`config/perfil.json` y complétalo; si falta, Flux genera mensajes genéricos y lo avisa.

---

## 10. Verificar que todo quedó bien

```bash
./start_flux.sh --test        # toda la suite
```

Al escribir esta guía la suite daba **598 pruebas, todas en verde**. Un número parecido (o mayor) indica que el equipo
quedó bien. Si alguna falla, mira la sección 11 antes de asumir que algo está roto.

Para probar solo FluxCode:

```bash
.venv/bin/python -m pytest tests/test_novacode*.py -q
```

---

## 11. Problemas frecuentes

| Síntoma | Qué hacer |
|---|---|
| `Flux necesita Python 3.11 o superior` | Instala un Python más nuevo y borra `.venv/` antes de repetir `--setup` |
| La instalación de dependencias falla | Lee el paquete que da error. Con un Python muy nuevo o muy viejo puede faltar una rueda precompilada: prueba otra versión 3.11 o superior (borra `.venv/` antes de repetir) |
| `--setup` dice "no pude instalar Chromium" | Es solo el navegador de Flux (descarga de ~100 MB) y el script oculta la causa, que suele ser la red. Repite a mano: `./.venv/bin/python -m playwright install chromium` |
| Flux arranca "sin recordarte" | Falta el vault en `OBSIDIAN_VAULT/Nova/` (sección 9). Compruébalo con `ls "$HOME/Documents/Obsidian Vault/Nova"` |
| Ollama no responde | Abre Ollama.app o `ollama serve`; `./start_flux.sh` también lo intenta arrancar |
| El modelo no aparece | `ollama list`; si falta, `ollama pull <modelo>` (sección 3) |
| La cámara o el micrófono no funcionan | Permisos de la sección 4 |
| El aplauso no abre Flux | El detector no abre nada si ya hay un `main.py` vivo, aunque esté colgado (estado `U` en `ps`). Diagnóstico: `ps -o pid=,stat=,%cpu= -p $(pgrep -f main.py)`; un proceso en `U` con 0 % de CPU no muere ni con `kill -9` y solo se va reiniciando el equipo |
| Una prueba falla "solo en mi máquina" | Variables como `OLLAMA_MODEL` exportadas en tu shell pisan el `.env`; `env -u OLLAMA_MODEL ./start_flux.sh --test` lo descarta |
| El Designer rompe tras actualizar paquetes | `transformers` debe seguir en la rama 4.x dentro de `~/.nova-designer` |

El panel de **self-healing** (autodiagnóstico) y su documentación están en [`nova/healing/README.md`](nova/healing/README.md).

---

## 12. Notas para otros sistemas

- **Linux:** `start_flux.sh` y `novacode` son bash y sirven igual. Cambian los permisos (no hay TCC) y el instalador de Ollama
  (`curl -fsSL https://ollama.com/install.sh | sh`). Sin probar en este desarrollo.
- **Windows:** usa `start_flux.bat --setup` y `start_flux.bat`. FluxCode no trae lanzador `.bat`; el equivalente es
  `set PYTHONPATH=%CD%` y `.venv\Scripts\python -m nova.novacode.cli`. **Sin probar en Windows.**

---

## 13. Actualizar más adelante

```bash
git pull
./start_flux.sh --setup      # solo si cambió requirements.txt
```

## Referencias

- [`README_FLUX.md`](README_FLUX.md) — arquitectura modular de Flux y sus subsistemas
- [`nova/novacode/README.md`](nova/novacode/README.md) — FluxCode a fondo
- [`nova/designer/README.md`](nova/designer/README.md) — diseño 3D
- [`nova/healing/README.md`](nova/healing/README.md) — autodiagnóstico y reparación
- [`nova-phone/README.md`](nova-phone/README.md) — app del teléfono
- [`docs/`](docs/) — arquitectura, plan de implementación y paridad con OpenCode
