"""
Configuración central de Flux, leída de `.env` con valores por defecto seguros.

Por qué existe: hoy la configuración vive repartida en `config/api_keys.json`,
constantes dentro de `main.py` y rutas calculadas en cada módulo. Eso hace
imposible cambiar de modelo o apagar una capacidad sin editar código.

Compatibilidad: este módulo NO reemplaza `config/api_keys.json`. La clave de
Gemini se sigue leyendo de ahí (y el .env solo actúa como respaldo), para que
el flujo de `ui.wait_for_api_key()` siga funcionando igual que siempre.
"""

from __future__ import annotations

import json
import os
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path


def get_base_dir() -> Path:
    """Raíz del proyecto. Idéntica a la de main.py, incluido el caso congelado."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


BASE_DIR = get_base_dir()


def _load_dotenv(path: Path) -> dict[str, str]:
    """Parser de .env mínimo y sin dependencias.

    Se evita `python-dotenv` a propósito: es una dependencia más que puede
    faltar, y el formato que necesitamos es trivial. Soporta `KEY=valor`,
    comentarios con `#`, comillas simples/dobles y la palabra `export`.
    """
    data: dict[str, str] = {}
    if not path.exists():
        return data
    try:
        for raw in path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[7:].strip()
            if "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip()
            if value[:1] in ("'", '"'):
                # Valor entrecomillado: el contenido llega hasta la comilla de
                # cierre y todo lo que venga después (típicamente un
                # comentario) se descarta.
                quote = value[0]
                end = value.find(quote, 1)
                value = value[1:end] if end > 0 else value[1:]
            elif "#" in value:
                value = value.split("#", 1)[0].strip()
            if key:
                data[key] = value
    except Exception as exc:  # nunca romper el arranque por un .env raro
        print(f"[Flux/settings] .env ilegible ({exc!r}); se usan valores por defecto")
    return data


def _as_bool(value: str | bool | None, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "y", "on", "si", "sí")


def _as_int(value: str | int | None, default: int) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def _as_float(value: str | float | None, default: float) -> float:
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return default


@dataclass
class Settings:
    """Instantánea inmutable-en-la-práctica de la configuración."""

    # ── Rutas ──────────────────────────────────────────────────────────
    base_dir: Path = field(default_factory=lambda: BASE_DIR)

    # ── Ollama (cerebro de texto local) ────────────────────────────────
    ollama_host: str = "http://localhost:11434"
    ollama_model: str = "qwen3:14b"
    ollama_embed_model: str = "nomic-embed-text"
    # Modelo dedicado a tareas de código. Aparte del general a propósito: un
    # 7B especializado programa mejor que un 14B generalista, y sobre todo
    # ocupa 4,7 GB en vez de 9,3. En 16 GB de RAM esa diferencia decide si
    # Flux puede tener el modelo cargado mientras hace otra cosa.
    # Vacío = usar `ollama_model` para todo, como antes.
    ollama_code_model: str = "qwen2.5-coder:7b"
    ollama_timeout: int = 120
    ollama_connect_timeout: int = 5
    ollama_retries: int = 2
    ollama_keep_alive: str = "10m"
    ollama_num_ctx: int = 8192

    # ── Interruptores de capacidad ─────────────────────────────────────
    enable_browser: bool = True
    enable_computer_control: bool = True
    enable_memory: bool = True
    enable_bitwarden: bool = False
    enable_ollama: bool = True
    enable_semantic_memory: bool = True
    enable_autosave: bool = True
    enable_session_recovery: bool = True

    # ── Backend de razonamiento en texto: ollama | gemini | auto ───────
    llm_backend: str = "auto"

    # ── Persistencia ───────────────────────────────────────────────────
    autosave_interval: float = 5.0
    checkpoint_keep: int = 50
    session_stale_hours: float = 12.0

    # ── Memoria semántica ──────────────────────────────────────────────
    vector_backend: str = "auto"          # auto | chroma | sqlite | off
    semantic_top_k: int = 5

    # ── Memoria en Obsidian ────────────────────────────────────────────
    # El vault es la fuente de verdad de la memoria a largo plazo. Si se
    # apaga, o si la carpeta no está accesible, se vuelve solo al JSON.
    enable_obsidian_memory: bool = True
    obsidian_vault: str = "~/Documents/Obsidian Vault"
    obsidian_subdir: str = "Nova"
    # Respalda el vault en su repo privado cuando la memoria cambia. Lo hace
    # Flux y no launchd porque TCC bloquea a los agentes el acceso a
    # ~/Documents; ver `_schedule_sync` en nova/memory/obsidian.py.
    obsidian_autosync: bool = True
    # Segundos de espera para agrupar cambios seguidos en un solo respaldo.
    obsidian_autosync_delay: int = 120
    # Tope de lo que se INYECTA en el prompt, no de lo que se guarda. Lo que
    # no cabe se omite del prompt; en el vault se queda entero.
    memory_prompt_budget: int = 6000

    # ── Ejecución de código y control del equipo ───────────────────────
    max_fix_attempts: int = 3
    exec_timeout: int = 120
    require_confirm_dangerous: bool = True
    allow_outside_project: bool = False
    interpreter_backend: str = "native"   # native | open-interpreter
    # Cada tarea de código deja rama y commit propios cuando el archivo está
    # dentro de un repo git. Es estrictamente más seguro que sobrescribir sin
    # historial, que es lo que se hacía antes.
    code_git_integration: bool = True

    # ── Navegador ──────────────────────────────────────────────────────
    browser_channel: str = "chrome"       # chrome | chromium | msedge
    browser_headless: bool = False
    browser_timeout: int = 30000
    browser_profile_dir: str = ""

    # ── Logging ────────────────────────────────────────────────────────
    log_level: str = "INFO"
    log_max_bytes: int = 5 * 1024 * 1024
    log_backup_count: int = 5

    # ── Visión y reconocimiento facial ─────────────────────────────────
    enable_vision: bool = True
    vision_engine: str = "auto"           # auto | insightface | deepface
    vision_model_pack: str = "buffalo_l"
    # 0.40 de similitud coseno: medido en este equipo, la misma persona da
    # 0.93–0.98 y personas distintas −0.10–0.15. El umbral cae en mitad del
    # hueco, no es un número copiado de un tutorial.
    face_threshold: float = 0.40
    camera_index: int = 0
    # Análisis por segundo (no captura). Cada análisis cuesta ~90 ms de CPU;
    # a 2/s eran ~20 % de un núcleo compitiendo con el audio en tiempo real de
    # la conversación, que es lo que hacía caerse la sesión de voz. 1/s sigue
    # sobrando para saber quién está delante.
    camera_fps: float = 1.0
    # Resolución de captura. 640x480 basta para reconocer una cara a un metro
    # y decodifica cuatro veces más rápido que 720p.
    camera_width: int = 640
    camera_height: int = 480
    # Segundos sin usarse tras los que la cámara se apaga sola. 0 lo desactiva.
    # Sin esto, un "¿quién está delante?" dejaba la cámara encendida para
    # siempre, gastando CPU y con el indicador verde puesto.
    camera_idle_timeout: float = 120.0
    camera_reconnect_delay: float = 3.0
    camera_max_retries: int = 5
    save_snapshots: bool = False          # privacidad: apagado por defecto
    unknown_person_cooldown: float = 60.0

    # ── API local ──────────────────────────────────────────────────────
    enable_api: bool = False              # opt-in: abre un puerto
    api_host: str = "127.0.0.1"           # solo local, nunca 0.0.0.0 por defecto
    api_port: int = 8756
    api_token: str = ""                   # vacío → se genera uno al arrancar

    # ── Self-healing (autodiagnóstico y reparación) ────────────────────
    # Arranca en el modo más cobarde posible a propósito: mide y propone,
    # pero no toca nada. `SELF_HEALING_AUTO_REPAIR=true` con
    # `AUTO_REPAIR_MAX_RISK=LOW` es el primer escalón razonable.
    enable_self_healing: bool = True
    self_healing_auto_repair: bool = False
    self_healing_auto_repair_max_risk: str = "LOW"
    self_healing_max_repair_attempts: int = 3
    self_healing_max_rollbacks: int = 2
    self_healing_max_same_error: int = 3
    # Cada cuánto mide el monitor, en segundos. 300 = 5 minutos: bastante
    # para pillar una degradación, poco para notarse en el consumo.
    self_healing_interval: float = 300.0
    # Lecturas malas seguidas antes de dar un problema por real.
    self_healing_histeresis: int = 2
    # Días que se conservan los backups de reparación.
    self_healing_backup_days: int = 30

    # ── Diseño 3D (módulo designer) ────────────────────────────────────
    # Todo apagable por separado: si el equipo no tiene Blender, o no se
    # quiere gastar disco en los modelos, se desactiva la pieza que sobra y
    # el resto del Designer sigue funcionando.
    enable_designer: bool = True
    enable_blender: bool = True
    enable_image_to_3d: bool = True
    enable_webgl_viewer: bool = False     # etapa 4 opcional; la captura no

    # Generador de imágenes. `designer_sd_api` es un WebUI del usuario
    # (A1111/Forge/SD.Next); si no responde, Flux levanta el suyo en
    # `designer_sd_port` con `designer_python`.
    designer_sd_api: str = "http://127.0.0.1:7860"
    designer_sd_port: int = 7861
    designer_sd_model: str = "~/.nova-designer/models/v1-5-pruned-emaonly.safetensors"
    designer_sd_timeout: int = 900
    designer_autostart_sd: bool = True

    # Intérprete aparte donde vive torch. NUNCA es el de Flux: esa separación
    # es lo que impide que una actualización de PyTorch rompa el asistente.
    designer_python: str = "~/.nova-designer/designer-venv/bin/python"
    designer_triposr_dir: str = "~/.nova-designer/triposr"
    designer_mc_resolution: int = 256     # rejilla de marching cubes
    designer_3d_timeout: int = 900

    # Blender
    blender_path: str = ""                # vacío → se busca en los sitios de siempre
    # 8767 y no 8765: el 8765 ya lo usa `web/dashboard.py` (DEFAULT_PORT) y
    # también el callback de `setup_linkedin.py`. Poner ahí el puente haría
    # que Flux se peleara consigo misma según qué arrancara primero.
    blender_port: int = 8767
    blender_autostart: bool = True

    # Un solo worker: SD, TripoSR y Cycles se pelean por los mismos núcleos.
    designer_workers: int = 1
    # Captura del viewport tras cada acción (etapa 4). Cuesta ~0,3 s.
    designer_autocapture: bool = True

    # ── Credenciales ───────────────────────────────────────────────────
    bitwarden_session_env: str = "BW_SESSION"
    credential_cache_ttl: int = 900       # 15 min en RAM, nunca en disco

    # ── Gemini (compatibilidad con lo existente) ───────────────────────
    gemini_api_key: str = ""

    # ── Derivadas ──────────────────────────────────────────────────────
    @property
    def data_dir(self) -> Path:
        return self.base_dir / "data"

    @property
    def logs_dir(self) -> Path:
        return self.base_dir / "logs"

    @property
    def workspace_dir(self) -> Path:
        return self.base_dir / "workspace"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "nova.db"

    @property
    def vector_dir(self) -> Path:
        return self.data_dir / "chroma"

    @property
    def obsidian_vault_dir(self) -> Path:
        return Path(self.obsidian_vault).expanduser()

    @property
    def obsidian_nova_dir(self) -> Path:
        """Subcarpeta de Flux dentro del vault.

        Va en su propia carpeta a propósito: el vault es del usuario y Flux no
        tiene por qué ensuciar la raíz con sus notas.
        """
        return self.obsidian_vault_dir / self.obsidian_subdir

    @property
    def faces_dir(self) -> Path:
        return self.data_dir / "faces"

    @property
    def snapshots_dir(self) -> Path:
        return self.data_dir / "snapshots"

    @property
    def browser_profile_path(self) -> Path:
        if self.browser_profile_dir:
            return Path(self.browser_profile_dir).expanduser()
        return self.base_dir / "browser_profiles" / "default"

    def ensure_dirs(self) -> None:
        """Crea las carpetas de trabajo. Silencioso ante errores de permisos."""
        for path in (self.data_dir, self.logs_dir, self.workspace_dir,
                     self.faces_dir, self.browser_profile_path.parent):
            try:
                path.mkdir(parents=True, exist_ok=True)
            except Exception as exc:
                print(f"[Flux/settings] no pude crear {path}: {exc!r}")

    def as_dict(self) -> dict:
        """Volcado para logs y diagnóstico. Nunca incluye secretos."""
        out = {}
        for key, value in self.__dict__.items():
            if key == "gemini_api_key":
                out[key] = "***" if value else ""
            else:
                out[key] = str(value) if isinstance(value, Path) else value
        return out


_settings: Settings | None = None
_settings_lock = threading.Lock()


def _read_gemini_key(base: Path, env: dict) -> str:
    """La clave de Gemini vive en config/api_keys.json (fuente de verdad).

    El .env solo se usa si ese archivo no existe todavía, para no cambiar
    el comportamiento del asistente de configuración de la UI.
    """
    try:
        cfg = base / "config" / "api_keys.json"
        if cfg.exists():
            key = json.loads(cfg.read_text(encoding="utf-8")).get("gemini_api_key", "")
            if key:
                return key
    except Exception:
        pass
    return env.get("GEMINI_API_KEY", "") or os.environ.get("GEMINI_API_KEY", "")


def load_settings(base_dir: Path | None = None) -> Settings:
    """Construye Settings desde .env + variables de entorno reales.

    Precedencia: variable de entorno del proceso > .env > valor por defecto.
    Así se puede sobrescribir puntualmente sin editar el archivo.
    """
    base = Path(base_dir) if base_dir else BASE_DIR
    file_env = _load_dotenv(base / ".env")

    def get(key: str, default=None):
        if key in os.environ and os.environ[key] != "":
            return os.environ[key]
        return file_env.get(key, default)

    s = Settings(base_dir=base)

    s.ollama_host = str(get("OLLAMA_HOST", s.ollama_host)).rstrip("/")
    s.ollama_model = str(get("OLLAMA_MODEL", s.ollama_model))
    s.ollama_embed_model = str(get("OLLAMA_EMBED_MODEL", s.ollama_embed_model))
    s.ollama_code_model = str(get("OLLAMA_CODE_MODEL", s.ollama_code_model)).strip()
    s.ollama_timeout = _as_int(get("OLLAMA_TIMEOUT"), s.ollama_timeout)
    s.ollama_connect_timeout = _as_int(get("OLLAMA_CONNECT_TIMEOUT"), s.ollama_connect_timeout)
    s.ollama_retries = _as_int(get("OLLAMA_RETRIES"), s.ollama_retries)
    s.ollama_keep_alive = str(get("OLLAMA_KEEP_ALIVE", s.ollama_keep_alive))
    s.ollama_num_ctx = _as_int(get("OLLAMA_NUM_CTX"), s.ollama_num_ctx)

    s.enable_browser = _as_bool(get("ENABLE_BROWSER"), s.enable_browser)
    s.enable_computer_control = _as_bool(get("ENABLE_COMPUTER_CONTROL"), s.enable_computer_control)
    s.enable_memory = _as_bool(get("ENABLE_MEMORY"), s.enable_memory)
    s.enable_bitwarden = _as_bool(get("ENABLE_BITWARDEN"), s.enable_bitwarden)
    s.enable_ollama = _as_bool(get("ENABLE_OLLAMA"), s.enable_ollama)
    s.enable_semantic_memory = _as_bool(get("ENABLE_SEMANTIC_MEMORY"), s.enable_semantic_memory)
    s.enable_autosave = _as_bool(get("ENABLE_AUTOSAVE"), s.enable_autosave)
    s.enable_session_recovery = _as_bool(get("ENABLE_SESSION_RECOVERY"), s.enable_session_recovery)

    s.llm_backend = str(get("NOVA_LLM_BACKEND", s.llm_backend)).lower().strip()

    s.autosave_interval = _as_float(get("AUTOSAVE_INTERVAL"), s.autosave_interval)
    s.checkpoint_keep = _as_int(get("CHECKPOINT_KEEP"), s.checkpoint_keep)
    s.session_stale_hours = _as_float(get("SESSION_STALE_HOURS"), s.session_stale_hours)

    s.vector_backend = str(get("VECTOR_BACKEND", s.vector_backend)).lower().strip()
    s.semantic_top_k = _as_int(get("SEMANTIC_TOP_K"), s.semantic_top_k)

    s.enable_obsidian_memory = _as_bool(get("ENABLE_OBSIDIAN_MEMORY"), s.enable_obsidian_memory)
    s.obsidian_vault = str(get("OBSIDIAN_VAULT", s.obsidian_vault)).strip()
    s.obsidian_subdir = str(get("OBSIDIAN_SUBDIR", s.obsidian_subdir)).strip() or "Nova"
    s.obsidian_autosync = _as_bool(get("OBSIDIAN_AUTOSYNC"), s.obsidian_autosync)
    s.obsidian_autosync_delay = max(
        5, _as_int(get("OBSIDIAN_AUTOSYNC_DELAY"), s.obsidian_autosync_delay))
    s.memory_prompt_budget = _as_int(get("MEMORY_PROMPT_BUDGET"), s.memory_prompt_budget)

    s.max_fix_attempts = _as_int(get("MAX_FIX_ATTEMPTS"), s.max_fix_attempts)
    s.exec_timeout = _as_int(get("EXEC_TIMEOUT"), s.exec_timeout)
    s.require_confirm_dangerous = _as_bool(get("REQUIRE_CONFIRM_DANGEROUS"), s.require_confirm_dangerous)
    s.allow_outside_project = _as_bool(get("ALLOW_OUTSIDE_PROJECT"), s.allow_outside_project)
    s.interpreter_backend = str(get("INTERPRETER_BACKEND", s.interpreter_backend)).lower().strip()
    s.code_git_integration = _as_bool(get("CODE_GIT_INTEGRATION"), s.code_git_integration)

    s.browser_channel = str(get("BROWSER_CHANNEL", s.browser_channel)).lower().strip()
    s.browser_headless = _as_bool(get("BROWSER_HEADLESS"), s.browser_headless)
    s.browser_timeout = _as_int(get("BROWSER_TIMEOUT"), s.browser_timeout)
    s.browser_profile_dir = str(get("BROWSER_PROFILE_DIR", s.browser_profile_dir))

    s.log_level = str(get("LOG_LEVEL", s.log_level)).upper().strip()
    s.log_max_bytes = _as_int(get("LOG_MAX_BYTES"), s.log_max_bytes)
    s.log_backup_count = _as_int(get("LOG_BACKUP_COUNT"), s.log_backup_count)

    s.enable_vision = _as_bool(get("ENABLE_VISION"), s.enable_vision)
    s.vision_engine = str(get("VISION_ENGINE", s.vision_engine)).lower().strip()
    s.vision_model_pack = str(get("VISION_MODEL_PACK", s.vision_model_pack))
    s.face_threshold = _as_float(get("FACE_THRESHOLD"), s.face_threshold)
    s.camera_index = _as_int(get("CAMERA_INDEX"), s.camera_index)
    s.camera_fps = _as_float(get("CAMERA_FPS"), s.camera_fps)
    s.camera_width = _as_int(get("CAMERA_WIDTH"), s.camera_width)
    s.camera_height = _as_int(get("CAMERA_HEIGHT"), s.camera_height)
    s.camera_idle_timeout = _as_float(get("CAMERA_IDLE_TIMEOUT"),
                                      s.camera_idle_timeout)
    s.camera_reconnect_delay = _as_float(get("CAMERA_RECONNECT_DELAY"),
                                         s.camera_reconnect_delay)
    s.camera_max_retries = _as_int(get("CAMERA_MAX_RETRIES"), s.camera_max_retries)
    s.save_snapshots = _as_bool(get("SAVE_SNAPSHOTS"), s.save_snapshots)
    s.unknown_person_cooldown = _as_float(get("UNKNOWN_PERSON_COOLDOWN"),
                                          s.unknown_person_cooldown)

    s.enable_api = _as_bool(get("ENABLE_API"), s.enable_api)
    s.api_host = str(get("API_HOST", s.api_host)).strip()
    s.api_port = _as_int(get("API_PORT"), s.api_port)
    s.api_token = str(get("API_TOKEN", s.api_token)).strip()

    s.enable_self_healing = _as_bool(get("SELF_HEALING_ENABLED"),
                                     s.enable_self_healing)
    s.self_healing_auto_repair = _as_bool(get("SELF_HEALING_AUTO_REPAIR"),
                                          s.self_healing_auto_repair)
    # Un valor inválido cae a LOW, nunca a algo más permisivo: una errata
    # en el .env no puede ser lo que autorice a Flux a tocar código.
    _riesgo = str(get("AUTO_REPAIR_MAX_RISK", s.self_healing_auto_repair_max_risk)).strip().upper()
    s.self_healing_auto_repair_max_risk = (
        _riesgo if _riesgo in ("LOW", "MEDIUM", "HIGH", "CRITICAL") else "LOW")
    s.self_healing_max_repair_attempts = _as_int(
        get("MAX_REPAIR_ATTEMPTS"), s.self_healing_max_repair_attempts)
    s.self_healing_max_rollbacks = _as_int(
        get("MAX_ROLLBACKS"), s.self_healing_max_rollbacks)
    s.self_healing_max_same_error = _as_int(
        get("MAX_SAME_ERROR"), s.self_healing_max_same_error)
    s.self_healing_interval = _as_float(
        get("SELF_HEALING_INTERVAL"), s.self_healing_interval)
    s.self_healing_histeresis = _as_int(
        get("SELF_HEALING_HISTERESIS"), s.self_healing_histeresis)
    s.self_healing_backup_days = _as_int(
        get("SELF_HEALING_BACKUP_DAYS"), s.self_healing_backup_days)

    s.enable_designer = _as_bool(get("ENABLE_DESIGNER"), s.enable_designer)
    s.enable_blender = _as_bool(get("ENABLE_BLENDER"), s.enable_blender)
    s.enable_image_to_3d = _as_bool(get("ENABLE_IMAGE_TO_3D"), s.enable_image_to_3d)
    s.enable_webgl_viewer = _as_bool(get("ENABLE_WEBGL_VIEWER"), s.enable_webgl_viewer)
    # SD_API es el nombre que pide el pliego; DESIGNER_SD_API se acepta como
    # alias para quien prefiera el prefijo del módulo.
    s.designer_sd_api = str(get("SD_API", get("DESIGNER_SD_API",
                                              s.designer_sd_api))).rstrip("/")
    s.designer_sd_port = _as_int(get("DESIGNER_SD_PORT"), s.designer_sd_port)
    s.designer_sd_model = str(get("DESIGNER_SD_MODEL", s.designer_sd_model))
    s.designer_sd_timeout = _as_int(get("DESIGNER_SD_TIMEOUT"), s.designer_sd_timeout)
    s.designer_autostart_sd = _as_bool(get("DESIGNER_AUTOSTART_SD"),
                                       s.designer_autostart_sd)
    s.designer_python = str(get("DESIGNER_PYTHON", s.designer_python))
    s.designer_triposr_dir = str(get("DESIGNER_TRIPOSR_DIR", s.designer_triposr_dir))
    s.designer_mc_resolution = _as_int(get("DESIGNER_MC_RESOLUTION"),
                                       s.designer_mc_resolution)
    s.designer_3d_timeout = _as_int(get("DESIGNER_3D_TIMEOUT"), s.designer_3d_timeout)
    s.blender_path = str(get("BLENDER_PATH", s.blender_path))
    s.blender_port = _as_int(get("BLENDER_PORT"), s.blender_port)
    s.blender_autostart = _as_bool(get("BLENDER_AUTOSTART"), s.blender_autostart)
    s.designer_workers = max(1, _as_int(get("DESIGNER_WORKERS"), s.designer_workers))
    s.designer_autocapture = _as_bool(get("DESIGNER_AUTOCAPTURE"),
                                      s.designer_autocapture)

    s.bitwarden_session_env = str(get("BITWARDEN_SESSION_ENV", s.bitwarden_session_env))
    s.credential_cache_ttl = _as_int(get("CREDENTIAL_CACHE_TTL"), s.credential_cache_ttl)

    s.gemini_api_key = _read_gemini_key(base, file_env)

    if s.llm_backend not in ("auto", "ollama", "gemini"):
        s.llm_backend = "auto"
    if s.vector_backend not in ("auto", "chroma", "sqlite", "off"):
        s.vector_backend = "auto"
    # Un presupuesto ridículo dejaría a Flux sin identidad en el prompt; uno
    # enorme empujaría fuera al prompt del sistema. Se acota a un rango sano.
    s.memory_prompt_budget = max(1000, min(20000, s.memory_prompt_budget))

    return s


def get_settings(reload: bool = False) -> Settings:
    """Singleton con doble comprobación: seguro entre hilos y barato al repetir."""
    global _settings
    if _settings is not None and not reload:
        return _settings
    with _settings_lock:
        if _settings is None or reload:
            _settings = load_settings()
            _settings.ensure_dirs()
    return _settings
