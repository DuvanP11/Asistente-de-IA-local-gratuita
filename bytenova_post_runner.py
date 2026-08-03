#!/usr/bin/env python3
"""ByteNova — publicador automático de posts en LinkedIn.

Se dispara solo los martes y jueves a las 7:30am. Cada corrida toma el
siguiente post pendiente de la cola y lo publica.

El agendamiento es propio de cada sistema operativo:
  - Windows : Programador de tareas (schtasks)
  - macOS   : launchd (~/Library/LaunchAgents)
  - Linux   : no implementado — usar cron a mano (ver --install)

Uso manual (desde la carpeta del proyecto):
  python3 bytenova_post_runner.py             publica el siguiente
  python3 bytenova_post_runner.py --dry-run   muestra qué publicaría
  python3 bytenova_post_runner.py --status    estado de cola y tarea
  python3 bytenova_post_runner.py --install   crea la tarea programada
  python3 bytenova_post_runner.py --uninstall elimina la tarea

En Windows el intérprete es .venv\\Scripts\\python.exe en vez de python3.

Solo usa la librería estándar: bytenova_posts y bytenova_publisher tampoco
tienen dependencias externas, así que este script corre sin pip install.
"""
import datetime
import os
import subprocess
import sys
from pathlib import Path

IS_WINDOWS = sys.platform.startswith("win")
IS_MACOS   = sys.platform == "darwin"

_BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(_BASE / "web"))

# La consola de Windows es cp1252 y los posts llevan emojis — forzar UTF-8.
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

import bytenova_posts as queue          # noqa: E402
import bytenova_publisher as publisher  # noqa: E402

TASK_NAME   = "ByteNovaPublisher"
LOG_PATH    = _BASE / "config" / "bytenova_publish.log"

# macOS: launchd identifica el agente por su Label, y el .plist va en el
# LaunchAgents del usuario (no en /Library, que necesitaría root).
LAUNCHD_LABEL = "com.bytenova.publisher"
LAUNCHD_PLIST = Path.home() / "Library" / "LaunchAgents" / f"{LAUNCHD_LABEL}.plist"


def _log(msg: str) -> None:
    line = f"{datetime.datetime.now().isoformat(timespec='seconds')}  {msg}"
    print(line)
    try:
        with LOG_PATH.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def _notify(title: str, message: str) -> None:
    """Notificación de escritorio — best-effort, nunca lanza."""
    if IS_MACOS:
        # osascript viene con el sistema, así que no hace falta plyer.
        # Las comillas dobles se escapan porque el texto va dentro de un
        # literal de AppleScript.
        def esc(s: str) -> str:
            return s.replace("\\", "\\\\").replace('"', '\\"')
        try:
            subprocess.run(
                ["osascript", "-e",
                 f'display notification "{esc(message)}" with title "{esc(title)}"'],
                check=False, capture_output=True,
            )
            return
        except Exception:
            pass
    try:
        from plyer import notification
        notification.notify(title=title, message=message, timeout=20)
        return
    except Exception:
        pass
    if IS_WINDOWS:
        try:
            subprocess.run(["msg", "*", "/TIME:60", f"{title}: {message}"], check=False)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Publicar
# ---------------------------------------------------------------------------
def run(dry_run: bool = False) -> int:
    post = queue.next_pending()
    if post is None:
        _log("Cola vacía — no hay posts pendientes.")
        if not dry_run:
            _notify("ByteNova",
                    "Se acabó la cola de posts de LinkedIn. Genera más tarjetas "
                    "para seguir publicando.")
        return 0

    title = post.get("title", post.get("id", "?"))
    image = post.get("image") or None

    if dry_run:
        _log(f"[DRY-RUN] Publicaría: {title}")
        print("\n--- Texto del post ---")
        print(post.get("text", ""))
        print(f"\n--- Imagen --- {image}")
        return 0

    _log(f"Publicando: {title}")
    try:
        res = publisher.publish_linkedin(post.get("text", ""), image_path=image)
    except publisher.PublishError as exc:
        _log(f"FALLÓ ({title}): {exc}")
        _notify("ByteNova — error al publicar", str(exc))
        return 1

    queue.mark_published(post["id"], res.get("url", ""))
    st = queue.queue_status()
    _log(f"Publicado OK: {title} -> {res.get('url', '')}  "
         f"(quedan {st['pending']} en cola)")
    _notify("ByteNova — publicado en LinkedIn",
            f"{title}. Quedan {st['pending']} posts en la cola.")
    return 0


# ---------------------------------------------------------------------------
# Estado
# ---------------------------------------------------------------------------
def _task_exists() -> bool:
    if IS_MACOS:
        # El .plist puede existir sin estar cargado; lo que importa para
        # "¿se va a disparar?" es que launchd lo tenga registrado.
        if not LAUNCHD_PLIST.exists():
            return False
        r = subprocess.run(["launchctl", "list"], capture_output=True, text=True)
        return LAUNCHD_LABEL in (r.stdout or "")
    if IS_WINDOWS:
        r = subprocess.run(["schtasks", "/Query", "/TN", TASK_NAME],
                           capture_output=True, text=True)
        return r.returncode == 0
    return False


def status() -> int:
    st = queue.queue_status()
    print(f"Cola de posts : {st['pending']} pendientes / "
          f"{st['published']} publicados / {st['total']} total")
    nxt = queue.next_pending()
    print("Siguiente     :", nxt["title"] if nxt else "— (cola vacía)")
    agendador = "launchd" if IS_MACOS else ("Windows" if IS_WINDOWS else "cron")
    print(f"Tarea {agendador:<8}:", "instalada (martes y jueves 7:30am)"
          if _task_exists() else "NO instalada — corre con --install")
    # linkedin_status() lanza PublishError si todavía no existe
    # config/bytenova_social.json. --status debe poder verse antes de
    # configurar nada, así que lo tratamos como "sin conectar".
    try:
        li = publisher.linkedin_status()
        estado = ("conectado" if li["connected"] and not li["expired"]
                  else "revisar conexión (corre setup_linkedin.py)")
    except publisher.PublishError as exc:
        estado = f"sin configurar — {exc}"
    except Exception as exc:  # noqa: BLE001
        estado = f"no se pudo verificar ({exc.__class__.__name__}: {exc})"
    print("LinkedIn      :", estado)
    return 0


# ---------------------------------------------------------------------------
# Instalar / desinstalar la tarea programada
# ---------------------------------------------------------------------------
def _install_macos() -> int:
    """Registra un LaunchAgent que corre martes y jueves a las 7:30am.

    Va en ~/Library/LaunchAgents (ámbito de usuario) para no pedir root.
    Un LaunchAgent solo corre con el usuario logueado — si el Mac está
    apagado o con sesión cerrada a esa hora, launchd dispara la corrida
    apenas vuelvas a entrar, no la pierde.
    """
    runner = _BASE / "bytenova_post_runner.py"
    plist = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>{LAUNCHD_LABEL}</string>
    <key>ProgramArguments</key>
    <array>
        <string>{sys.executable}</string>
        <string>{runner}</string>
    </array>
    <key>WorkingDirectory</key>
    <string>{_BASE}</string>
    <key>StartCalendarInterval</key>
    <array>
        <dict>
            <key>Weekday</key><integer>2</integer>
            <key>Hour</key><integer>7</integer>
            <key>Minute</key><integer>30</integer>
        </dict>
        <dict>
            <key>Weekday</key><integer>4</integer>
            <key>Hour</key><integer>7</integer>
            <key>Minute</key><integer>30</integer>
        </dict>
    </array>
    <key>StandardOutPath</key>
    <string>{_BASE / 'config' / 'bytenova_launchd.out.log'}</string>
    <key>StandardErrorPath</key>
    <string>{_BASE / 'config' / 'bytenova_launchd.err.log'}</string>
    <key>RunAtLoad</key>
    <false/>
</dict>
</plist>
"""
    LAUNCHD_PLIST.parent.mkdir(parents=True, exist_ok=True)
    LAUNCHD_PLIST.write_text(plist, encoding="utf-8")

    uid    = os.getuid()
    target = f"gui/{uid}"
    # Si ya estaba cargado hay que sacarlo antes o bootstrap falla con EEXIST.
    subprocess.run(["launchctl", "bootout", f"{target}/{LAUNCHD_LABEL}"],
                   capture_output=True, text=True)
    r = subprocess.run(["launchctl", "bootstrap", target, str(LAUNCHD_PLIST)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        # launchctl viejo (macOS < 10.11) no tiene bootstrap.
        r = subprocess.run(["launchctl", "load", "-w", str(LAUNCHD_PLIST)],
                           capture_output=True, text=True)
    if r.returncode != 0:
        _log("No se pudo cargar el LaunchAgent: " + (r.stderr or r.stdout).strip())
        return 1
    _log(f"LaunchAgent creado: publica martes y jueves a las 7:30am ({LAUNCHD_PLIST}).")
    return 0


def install() -> int:
    if IS_MACOS:
        return _install_macos()
    if not IS_WINDOWS:
        print("Agendamiento automático no implementado para esta plataforma.")
        print("Agrégalo a cron con:  crontab -e")
        print(f"  30 7 * * 2,4  cd {_BASE} && {sys.executable} bytenova_post_runner.py")
        return 1

    python_exe = Path(sys.executable)
    pythonw = python_exe.parent / "pythonw.exe"
    if pythonw.exists():
        python_exe = pythonw

    runner = _BASE / "bytenova_post_runner.py"
    start  = datetime.date.today().isoformat() + "T07:30:00"
    xml_path = _BASE / "config" / "_bytenova_task.xml"

    xml = (
        '<?xml version="1.0" encoding="UTF-16"?>\n'
        '<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">\n'
        '  <RegistrationInfo><Description>ByteNova — publicador automático de LinkedIn</Description></RegistrationInfo>\n'
        '  <Triggers><CalendarTrigger>\n'
        f'    <StartBoundary>{start}</StartBoundary>\n'
        '    <Enabled>true</Enabled>\n'
        '    <ScheduleByWeek>\n'
        '      <DaysOfWeek><Tuesday/><Thursday/></DaysOfWeek>\n'
        '      <WeeksInterval>1</WeeksInterval>\n'
        '    </ScheduleByWeek>\n'
        '  </CalendarTrigger></Triggers>\n'
        '  <Settings>\n'
        '    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>\n'
        '    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>\n'
        '    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>\n'
        '    <StartWhenAvailable>true</StartWhenAvailable>\n'
        '    <ExecutionTimeLimit>PT10M</ExecutionTimeLimit>\n'
        '    <Enabled>true</Enabled>\n'
        '  </Settings>\n'
        '  <Principals><Principal>\n'
        '    <LogonType>InteractiveToken</LogonType>\n'
        '    <RunLevel>LeastPrivilege</RunLevel>\n'
        '  </Principal></Principals>\n'
        '  <Actions><Exec>\n'
        f'    <Command>{python_exe}</Command>\n'
        f'    <Arguments>"{runner}"</Arguments>\n'
        f'    <WorkingDirectory>{_BASE}</WorkingDirectory>\n'
        '  </Exec></Actions>\n'
        '</Task>'
    )
    xml_path.write_text(xml, encoding="utf-16")
    r = subprocess.run(
        ["schtasks", "/Create", "/TN", TASK_NAME, "/XML", str(xml_path), "/F"],
        capture_output=True, text=True,
    )
    try:
        xml_path.unlink(missing_ok=True)
    except Exception:
        pass

    if r.returncode != 0:
        _log("No se pudo crear la tarea: " + (r.stderr or r.stdout).strip())
        return 1
    _log("Tarea creada: publica martes y jueves a las 7:30am.")
    return 0


def uninstall() -> int:
    if IS_MACOS:
        r = subprocess.run(
            ["launchctl", "bootout", f"gui/{os.getuid()}/{LAUNCHD_LABEL}"],
            capture_output=True, text=True,
        )
        if r.returncode != 0:
            subprocess.run(["launchctl", "unload", "-w", str(LAUNCHD_PLIST)],
                           capture_output=True, text=True)
        try:
            LAUNCHD_PLIST.unlink(missing_ok=True)
        except Exception as exc:
            print("No se pudo borrar el plist:", exc)
            return 1
        print("LaunchAgent eliminado.")
        return 0

    if not IS_WINDOWS:
        print("Nada que desinstalar en esta plataforma (revisa tu crontab).")
        return 0

    r = subprocess.run(["schtasks", "/Delete", "/TN", TASK_NAME, "/F"],
                       capture_output=True, text=True)
    if r.returncode != 0:
        print("No se pudo eliminar la tarea:", (r.stderr or r.stdout).strip())
        return 1
    print("Tarea eliminada.")
    return 0


if __name__ == "__main__":
    arg = sys.argv[1] if len(sys.argv) > 1 else ""
    if arg == "--status":
        sys.exit(status())
    if arg == "--install":
        sys.exit(install())
    if arg == "--uninstall":
        sys.exit(uninstall())
    sys.exit(run(dry_run=(arg == "--dry-run")))
