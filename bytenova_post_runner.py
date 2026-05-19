#!/usr/bin/env python3
"""ByteNova — publicador automático de posts en LinkedIn.

Lo dispara el Programador de tareas de Windows los martes y jueves a las 7:30am.
Cada corrida toma el siguiente post pendiente de la cola y lo publica.

Uso manual (desde la carpeta Mark-XXXIX):
  .venv\\Scripts\\python.exe bytenova_post_runner.py             publica el siguiente
  .venv\\Scripts\\python.exe bytenova_post_runner.py --dry-run   muestra qué publicaría
  .venv\\Scripts\\python.exe bytenova_post_runner.py --status    estado de cola y tarea
  .venv\\Scripts\\python.exe bytenova_post_runner.py --install   crea la tarea programada
  .venv\\Scripts\\python.exe bytenova_post_runner.py --uninstall elimina la tarea
"""
import datetime
import subprocess
import sys
from pathlib import Path

_BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(_BASE / "web"))

# La consola de Windows es cp1252 y los posts llevan emojis — forzar UTF-8.
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

import bytenova_posts as queue          # noqa: E402
import bytenova_publisher as publisher  # noqa: E402

TASK_NAME = "ByteNovaPublisher"
LOG_PATH  = _BASE / "config" / "bytenova_publish.log"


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
    try:
        from plyer import notification
        notification.notify(title=title, message=message, timeout=20)
        return
    except Exception:
        pass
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
    r = subprocess.run(["schtasks", "/Query", "/TN", TASK_NAME],
                       capture_output=True, text=True)
    return r.returncode == 0


def status() -> int:
    st = queue.queue_status()
    print(f"Cola de posts : {st['pending']} pendientes / "
          f"{st['published']} publicados / {st['total']} total")
    nxt = queue.next_pending()
    print("Siguiente     :", nxt["title"] if nxt else "— (cola vacía)")
    print("Tarea Windows :", "instalada (martes y jueves 7:30am)"
          if _task_exists() else "NO instalada — corre con --install")
    li = publisher.linkedin_status()
    print("LinkedIn      :", "conectado" if li["connected"] and not li["expired"]
          else "revisar conexión (corre setup_linkedin.py)")
    return 0


# ---------------------------------------------------------------------------
# Instalar / desinstalar la tarea programada
# ---------------------------------------------------------------------------
def install() -> int:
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
