"""
API HTTP local de Nova.

Expone las capacidades del paquete modular a otros programas del equipo.
Se apaga por defecto (`ENABLE_API=false`): abrir un puerto es una decisión
que se toma a propósito, no algo que aparezca solo tras una actualización.

**Seguridad.** No es un servicio público y no está construido para serlo:

* escucha en `127.0.0.1`, nunca en `0.0.0.0`;
* exige un token (cabecera `X-Nova-Token` o `?token=`) que se genera al
  arrancar si no se fijó uno, y se compara con `secrets.compare_digest` para
  no filtrar información por el tiempo de respuesta;
* `/execute` pasa por las mismas guardas que el resto de Nova — comandos
  destructivos bloqueados, sandbox de rutas, timeout;
* las acciones que necesitarían confirmación se **rechazan**, no se ejecutan:
  al otro lado de HTTP no hay nadie a quien preguntar.

Convive con `web/dashboard.py`, que sigue igual y en su propio puerto: aquel
sirve el panel del teléfono, este es una API para programas.
"""

# OJO: este módulo NO usa `from __future__ import annotations` a propósito.
# Con él, las anotaciones quedan como texto y FastAPI las resuelve mirando el
# espacio de nombres del MÓDULO; como FastAPI y pydantic se importan dentro de
# build_app() (para que nova/ siga siendo importable sin ellos), no
# encontraría `Request` ni los modelos, y trataría cada uno como un parámetro
# de consulta obligatorio. El síntoma es un 422 en todos los endpoints.

import secrets
import threading
import time
from pathlib import Path
from typing import Any, Optional

from nova.logging_setup import get_logger

_log = get_logger("app")

_server_thread: Optional[threading.Thread] = None
_server = None
_token: str = ""
_started_at: float = 0.0
_lock = threading.Lock()


def get_token() -> str:
    """Token de la sesión, generado al vuelo si no se fijó en .env."""
    global _token
    if _token:
        return _token
    from nova.settings import get_settings
    configurado = get_settings().api_token
    _token = configurado or secrets.token_urlsafe(24)
    return _token


def build_app():
    """Construye la aplicación FastAPI. Importa FastAPI solo aquí."""
    from fastapi import FastAPI, HTTPException, Request, Depends
    from fastapi.responses import JSONResponse
    from pydantic import BaseModel, Field

    from nova.api.facade import get_nova

    app = FastAPI(
        title="Nova API local",
        version="1.0.0",
        description="Acceso local a las capacidades de Nova. Solo 127.0.0.1.",
        docs_url="/docs",
    )

    # ── Autenticación ─────────────────────────────────────────────────

    async def require_token(request: Request) -> None:
        esperado = get_token()
        recibido = (request.headers.get("X-Nova-Token")
                    or request.query_params.get("token")
                    or "")
        # compare_digest: comparar con == filtra el prefijo correcto por el
        # tiempo que tarda en fallar.
        if not secrets.compare_digest(str(recibido), esperado):
            raise HTTPException(status_code=401, detail="token inválido o ausente")

    protegido = [Depends(require_token)]

    # ── Modelos de entrada ────────────────────────────────────────────

    class ChatIn(BaseModel):
        message: str = Field(..., min_length=1, max_length=20000)
        system: Optional[str] = None
        temperature: float = 0.7
        remember: bool = True

    class ExecuteIn(BaseModel):
        command: Optional[str] = None
        code: Optional[str] = None
        cwd: Optional[str] = None
        timeout: Optional[int] = None

    class BrowserOpenIn(BaseModel):
        url: str
        read: bool = False
        profile: str = "default"

    class CompareIn(BaseModel):
        # Rutas o imágenes en base64 (data:image/...;base64,...)
        image1: str
        image2: str

    class RegisterIn(BaseModel):
        name: str = Field(..., min_length=1, max_length=80)
        images: list[str] = Field(default_factory=list)
        from_camera: bool = False

    # ── Salud ─────────────────────────────────────────────────────────

    @app.get("/health")
    async def health():
        """Sin token: es la sonda que dice si el servicio está vivo."""
        nova = get_nova()
        info = {
            "status": "ok",
            "version": "1.0.0",
            "uptime": round(time.time() - _started_at, 1) if _started_at else 0,
        }
        try:
            estado = nova.status()
            info["llm"] = estado.get("llm", {}).get("effective", "?")
            info["memory"] = estado.get("memory", {}).get("backend", "?")
            info["db_schema"] = nova.db.current_version()
        except Exception as exc:
            info["status"] = "degraded"
            info["error"] = str(exc)
        return info

    # ── Conversación ──────────────────────────────────────────────────

    @app.post("/chat", dependencies=protegido)
    async def chat(body: ChatIn):
        import anyio
        nova = get_nova()

        def _think():
            # Se le da a la respuesta el contexto que Nova ya recuerda: sin
            # esto, la API sería un modelo pelado y no "Nova".
            contexto = nova.memory_context(body.message, max_chars=800)
            sistema = body.system or ""
            if contexto:
                sistema = (sistema + "\n\n" + contexto).strip()
            texto = nova.think(body.message, system=sistema or None,
                               temperature=body.temperature)
            if body.remember:
                nova.session.add_message("user", body.message)
                nova.session.add_message("assistant", texto)
            return texto

        # to_thread: el router puede tardar 30 s con un modelo de 14B, y
        # bloquear el bucle de eventos dejaría colgadas las demás peticiones.
        respuesta = await anyio.to_thread.run_sync(_think)
        return {"reply": respuesta, "backend": get_nova().brain.last_backend}

    # ── Ejecución ─────────────────────────────────────────────────────

    @app.post("/execute", dependencies=protegido)
    async def execute(body: ExecuteIn):
        import anyio
        nova = get_nova()

        if not body.command and not body.code:
            raise HTTPException(status_code=400,
                                detail="hace falta 'command' o 'code'")

        def _run():
            if body.code:
                return nova.computer.run_python(
                    body.code, timeout=body.timeout, cwd=body.cwd)
            return nova.computer.run_shell(
                body.command, cwd=body.cwd, timeout=body.timeout)

        resultado = await anyio.to_thread.run_sync(_run)
        return {
            "ok": resultado.ok,
            "stdout": resultado.stdout,
            "stderr": resultado.stderr,
            "exit_code": resultado.exit_code,
            "duration": round(resultado.duration, 3),
            "timed_out": resultado.timed_out,
            "blocked": resultado.blocked_reason,
        }

    # ── Navegador ─────────────────────────────────────────────────────

    @app.post("/browser/open", dependencies=protegido)
    async def browser_open(body: BrowserOpenIn):
        import anyio
        nova = get_nova()

        if not nova.settings.enable_browser:
            raise HTTPException(status_code=503,
                                detail="el navegador está desactivado (.env)")

        def _open():
            navegador = nova.browser(body.profile)
            url = navegador.goto(body.url)
            salida = {"url": url}
            if body.read:
                salida["text"] = navegador.text()[:8000]
            return salida

        try:
            return await anyio.to_thread.run_sync(_open)
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc))

    # ── Visión ────────────────────────────────────────────────────────

    @app.post("/vision/compare", dependencies=protegido)
    async def vision_compare(body: CompareIn):
        import anyio
        from nova.vision import compare_faces

        resultado = await anyio.to_thread.run_sync(
            compare_faces, body.image1, body.image2)
        if resultado.get("error"):
            # 422: la petición es válida pero las imágenes no sirven.
            return JSONResponse(status_code=422, content=resultado)
        return resultado

    @app.post("/vision/register", dependencies=protegido)
    async def vision_register(body: RegisterIn):
        import anyio
        from nova.vision import get_recognizer, get_camera

        def _register():
            imagenes = list(body.images)
            if body.from_camera:
                camara = get_camera()
                if not camara.running:
                    arranque = camara.start()
                    if not arranque.get("ok"):
                        return {"ok": False, "error": arranque.get("error")}
                    time.sleep(1.5)     # que llegue algún fotograma
                frame = camara.capture_frame()
                if frame is None:
                    return {"ok": False, "error": "la cámara no dio ninguna imagen"}
                imagenes.append(frame)
            if not imagenes:
                return {"ok": False, "error": "no me diste imágenes ni pediste la cámara"}
            return get_recognizer().register(body.name, imagenes)

        resultado = await anyio.to_thread.run_sync(_register)
        if not resultado.get("ok"):
            return JSONResponse(status_code=422, content=resultado)
        return resultado

    @app.get("/vision/current-person", dependencies=protegido)
    async def vision_current_person():
        import anyio
        from nova.vision import identify_current_person
        return await anyio.to_thread.run_sync(identify_current_person)

    @app.post("/vision/camera/{action}", dependencies=protegido)
    async def vision_camera(action: str):
        import anyio
        from nova.vision import start_camera, stop_camera, get_camera

        if action == "start":
            return await anyio.to_thread.run_sync(start_camera)
        if action == "stop":
            return await anyio.to_thread.run_sync(stop_camera)
        if action == "status":
            return get_camera().stats()
        raise HTTPException(status_code=400,
                            detail="acción válida: start, stop o status")

    @app.get("/vision/people", dependencies=protegido)
    async def vision_people():
        from nova.vision import list_people
        return {"people": list_people()}

    @app.get("/vision/events", dependencies=protegido)
    async def vision_events(limit: int = 20):
        from nova.vision import get_camera
        return {"events": get_camera().recent_events(limit)}

    # ── Diseño 3D (etapa 9 del Designer) ──────────────────────────────
    #
    # Las operaciones pesadas devuelven `task_id` en vez de bloquear: un
    # render con Cycles puede tardar minutos y ningún cliente HTTP razonable
    # espera tanto. Se consulta el progreso en /designer/tasks.

    class ConceptIn(BaseModel):
        brief: str = Field(..., min_length=1, max_length=2000)
        count: int = Field(default=4, ge=1, le=8)
        style: str = ""
        name: str = ""
        wait: bool = False          # True: bloquea hasta terminar

    class ImageTo3DIn(BaseModel):
        image: Optional[str] = None     # ruta; por defecto, el concepto elegido
        format: str = "glb"
        wait: bool = False

    class BlenderCommandIn(BaseModel):
        command: str = Field(..., min_length=1, max_length=500)

    class RenderIn(BaseModel):
        engine: str = "fast"            # fast | realista
        width: int = Field(default=1280, ge=64, le=7680)
        height: int = Field(default=720, ge=64, le=4320)
        transparent: bool = False
        wait: bool = False

    class ExportIn(BaseModel):
        format: str = "stl"
        path: Optional[str] = None

    def _designer():
        nova = get_nova()
        if not nova.settings.enable_designer:
            raise HTTPException(status_code=503,
                                detail="el Designer está desactivado (.env)")
        return nova.designer

    @app.post("/designer/concept", dependencies=protegido)
    async def designer_concept(body: ConceptIn):
        import anyio
        designer = _designer()

        def _run():
            if body.name:
                designer.new_project(body.name, brief=body.brief, style=body.style)
            return designer.concepts(body.brief, count=body.count,
                                     style=body.style, background=not body.wait)

        resultado = await anyio.to_thread.run_sync(_run)
        if not resultado.get("ok"):
            return JSONResponse(status_code=422, content=resultado)
        return resultado

    @app.post("/designer/image-to-3d", dependencies=protegido)
    async def designer_image_to_3d(body: ImageTo3DIn):
        import anyio
        designer = _designer()
        resultado = await anyio.to_thread.run_sync(
            lambda: designer.to_3d(source=body.image or "", fmt=body.format,
                                   background=not body.wait))
        if not resultado.get("ok"):
            return JSONResponse(status_code=422, content=resultado)
        return resultado

    @app.post("/designer/blender/command", dependencies=protegido)
    async def designer_blender_command(body: BlenderCommandIn):
        import anyio
        designer = _designer()
        resultado = await anyio.to_thread.run_sync(designer.command, body.command)
        if resultado.get("unparsed"):
            # 422 y no 400: la petición es válida, lo que no se entiende es la
            # orden. El cuerpo lleva el vocabulario admitido.
            return JSONResponse(status_code=422, content=resultado)
        if not resultado.get("ok"):
            return JSONResponse(status_code=500, content=resultado)
        return resultado

    @app.post("/designer/render", dependencies=protegido)
    async def designer_render(body: RenderIn):
        import anyio
        designer = _designer()

        def _run():
            orden = (f"render {'realista' if body.engine != 'fast' else 'rápido'} "
                     f"{body.width}x{body.height}"
                     + (" fondo transparente" if body.transparent else ""))
            # Se pasa por el mismo camino que la voz para que el resultado, el
            # historial y la captura sean idénticos vengan de donde vengan.
            return designer.command(orden)

        resultado = await anyio.to_thread.run_sync(_run)
        if not resultado.get("ok"):
            return JSONResponse(status_code=500, content=resultado)
        if body.wait and resultado.get("task"):
            tarea = await anyio.to_thread.run_sync(
                designer.queue.wait, resultado["task"], 1800.0)
            return tarea.as_dict() if tarea else resultado
        return resultado

    @app.post("/designer/export", dependencies=protegido)
    async def designer_export(body: ExportIn):
        import anyio
        designer = _designer()

        def _run():
            proyecto = designer.project(create_if_missing=False)
            if proyecto is None:
                raise HTTPException(status_code=404,
                                    detail="no hay ningún diseño en curso")
            from nova.designer import exports
            ruta = exports.export(proyecto, body.format, destino=body.path,
                                  bridge=designer.bridge)
            return {"ok": True, "path": str(ruta), "format": body.format,
                    "bytes": ruta.stat().st_size}

        try:
            return await anyio.to_thread.run_sync(_run)
        except HTTPException:
            raise
        except Exception as exc:
            return JSONResponse(status_code=422,
                                content={"ok": False, "error": str(exc)})

    @app.get("/designer/session", dependencies=protegido)
    async def designer_session():
        designer = _designer()
        proyecto = designer.project(create_if_missing=False)
        return {
            "ok": True,
            "project": proyecto.as_dict() if proyecto else None,
            "operations": proyecto.operations(limit=20) if proyecto else [],
            "tasks": designer.task_status(),
            "status": designer.status(),
        }

    @app.get("/designer/tasks", dependencies=protegido)
    async def designer_tasks(task_id: str = ""):
        return _designer().task_status(task_id)

    # ── Memoria y estado ──────────────────────────────────────────────

    @app.get("/memory/search", dependencies=protegido)
    async def memory_search(q: str, top_k: int = 5):
        import anyio
        nova = get_nova()
        aciertos = await anyio.to_thread.run_sync(nova.recall, q, top_k)
        return {"results": [
            {"text": h.text, "score": round(h.score, 4), "metadata": h.metadata}
            for h in aciertos
        ]}

    @app.get("/status", dependencies=protegido)
    async def status():
        return get_nova().status()

    # ── Errores ───────────────────────────────────────────────────────

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception):
        """Nada de tracebacks por HTTP: podrían llevar rutas o secretos."""
        _log.error("API %s %s falló: %r", request.method, request.url.path, exc,
                   exc_info=True)
        return JSONResponse(
            status_code=500,
            content={"error": "fallo interno", "detail": str(exc)[:300]},
        )

    return app


def start_api(background: bool = True) -> dict:
    """Arranca el servidor. Devuelve dónde escucha y con qué token."""
    global _server_thread, _server, _started_at

    from nova.settings import get_settings
    s = get_settings()

    if not s.enable_api:
        return {"ok": False, "error": "la API está desactivada (ENABLE_API=false)"}

    with _lock:
        if _server_thread is not None and _server_thread.is_alive():
            return {"ok": True, "already_running": True,
                    "url": f"http://{s.api_host}:{s.api_port}",
                    "token": get_token()}

        try:
            import uvicorn
        except ImportError:
            return {"ok": False, "error": "falta uvicorn: pip install uvicorn"}

        host = s.api_host
        if host not in ("127.0.0.1", "localhost", "::1"):
            # Publicar esto en la red daría a cualquiera del wifi una vía para
            # ejecutar comandos en el equipo. Si de verdad hace falta, que sea
            # detrás de un túnel, no cambiando una variable sin querer.
            _log.warning("API_HOST=%r no es local; la fuerzo a 127.0.0.1", host)
            host = "127.0.0.1"

        app = build_app()
        config = uvicorn.Config(app, host=host, port=s.api_port,
                                log_level="warning", access_log=False)
        _server = uvicorn.Server(config)
        _started_at = time.time()

        if not background:
            _server.run()
            return {"ok": True, "url": f"http://{host}:{s.api_port}"}

        def _run():
            try:
                _server.run()
            except Exception as exc:
                _log.error("el servidor de la API murió: %r", exc)

        _server_thread = threading.Thread(target=_run, name="nova-api", daemon=True)
        _server_thread.start()

        # Esperar a que escuche de verdad antes de decir que está listo.
        for _ in range(50):
            if getattr(_server, "started", False):
                break
            time.sleep(0.1)

        url = f"http://{host}:{s.api_port}"
        _log.info("API local en %s (token en data/api_token.txt)", url)
        _write_token_file()
        return {"ok": True, "url": url, "token": get_token(),
                "docs": f"{url}/docs"}


def stop_api() -> dict:
    """Pide al servidor que se detenga."""
    global _server_thread, _server
    with _lock:
        if _server is None:
            return {"ok": True, "note": "no estaba arrancada"}
        try:
            _server.should_exit = True
        except Exception as exc:
            _log.debug("cierre de la API: %r", exc)
        hilo = _server_thread
        if hilo is not None and hilo.is_alive():
            hilo.join(timeout=5)
        _server_thread = None
        _server = None
        _log.info("API local detenida")
        return {"ok": True}


def _write_token_file() -> None:
    """Deja el token en un archivo con permisos 600.

    Un token en la línea de órdenes acaba en el historial del shell y en la
    lista de procesos; en un archivo solo legible por el usuario, no.
    """
    try:
        from nova.settings import get_settings
        destino = get_settings().data_dir / "api_token.txt"
        destino.write_text(get_token(), encoding="utf-8")
        destino.chmod(0o600)
    except Exception as exc:
        _log.debug("no pude escribir el archivo del token: %r", exc)


def api_status() -> dict:
    from nova.settings import get_settings
    s = get_settings()
    return {
        "enabled": s.enable_api,
        "running": bool(_server_thread and _server_thread.is_alive()),
        "host": s.api_host,
        "port": s.api_port,
        "uptime": round(time.time() - _started_at, 1) if _started_at else 0,
    }
