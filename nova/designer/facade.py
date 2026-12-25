"""
La cara del Designer: lo único que el resto de Flux necesita conocer.

Sigue el mismo contrato que `nova.api.facade.Flux`, porque quien la usa es la
misma clase de código — tools que hablan en voz alta y endpoints HTTP:

* los métodos **devuelven texto o dicts**, no lanzan por errores previsibles;
* los subsistemas se construyen **al primer uso** (abrir Blender o cargar
  Stable Diffusion no puede pasar por importar un módulo);
* lo pesado va **a la cola** y responde al momento con qué está haciendo.

El estado conversacional («el concepto 3», «esa pieza») vive en el proyecto,
en SQLite, no en atributos de esta clase: así «gíralo 45 grados» sigue
teniendo sentido después de reiniciar Flux.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from nova.logging_setup import get_logger

_log = get_logger("designer")


class Designer:
    """Punto de entrada único al diseño 3D."""

    def __init__(self):
        self._lock = threading.RLock()
        self._started = False

    # ── Configuración y arranque ──────────────────────────────────────

    @property
    def settings(self):
        from nova.settings import get_settings
        return get_settings()

    @property
    def store(self):
        from nova.designer.history import get_store
        return get_store()

    @property
    def queue(self):
        from nova.designer.tasks import get_queue
        return get_queue()

    @property
    def bridge(self):
        from nova.designer.blender_bridge import get_bridge
        return get_bridge()

    def start(self) -> dict:
        """Prepara lo barato. NO abre Blender ni carga modelos. Idempotente."""
        with self._lock:
            if self._started:
                return {"ok": True, "already": True}
            try:
                from nova.designer import paths
                paths.ensure_dirs()
                # Que la confirmación de sobrescritura salga por el mismo canal
                # que el resto de Flux (la UI, o la consola).
                try:
                    from nova.api.facade import get_nova
                    callback = getattr(get_nova(), "_confirm_callback", None)
                    if callback is not None:
                        paths.set_confirm_callback(callback)
                except Exception as exc:
                    _log.debug("sin canal de confirmación todavía: %r", exc)

                self.queue.start()
                self._started = True
                _log.info("Designer listo (workspace %s)", paths.designer_root())
                return {"ok": True}
            except Exception as exc:
                _log.error("el Designer no arrancó: %r", exc)
                return {"ok": False, "error": str(exc)}

    def shutdown(self) -> None:
        """Cierre ordenado: cola, servidor de conceptos y Blender nuestro."""
        for paso, accion in (
            ("cola", lambda: self.queue.stop(timeout=3)),
            ("conceptos", lambda: __import__(
                "nova.designer.concept.service",
                fromlist=["stop_server"]).stop_server()),
            # Blender NO se cierra a la fuerza: si el usuario lo tiene delante
            # con su diseño, cerrárselo porque Flux se apaga sería una forma
            # rápida de perderle el respeto al asistente. Solo se cierra el
            # que abrimos nosotros, y `stop()` ya distingue ese caso.
            ("blender", lambda: self.bridge.stop(force=False)),
        ):
            try:
                accion()
            except Exception as exc:
                _log.debug("cierre de %s: %r", paso, exc)
        self._started = False

    # ── Proyectos ─────────────────────────────────────────────────────

    def project(self, create_if_missing: bool = True, name: str = ""):
        """Proyecto en curso. Lo crea si no hay ninguno y se permite."""
        actual = self.store.current()
        if actual is not None:
            return actual
        if not create_if_missing:
            return None
        return self.store.create(name or "diseño")

    def new_project(self, name: str, brief: str = "", style: str = ""):
        self.start()
        proyecto = self.store.create(name, brief=brief, style=style)
        _log.info("Proyecto nuevo: %s (%s)", name, proyecto.id)
        return proyecto

    def resume_text(self) -> str:
        """Frase para ofrecer retomar un diseño al arrancar Flux (etapa 5).

        Devuelve "" si no hay nada que retomar. Igual que
        `integration.pending_recovery`, no pregunta por su cuenta: entrega el
        texto para que Flux lo diga con su voz.
        """
        try:
            if not self.settings.enable_designer:
                return ""
            proyecto = self.store.recoverable()
            if proyecto is None:
                return ""
            return (
                f"[PROYECTO DE DISEÑO PENDIENTE — cuéntaselo con tus palabras "
                f"y espera respuesta]\n"
                f"{proyecto.describe()}\n"
                f"Pregúntale si quiere seguir con ese diseño. Si dice que sí, "
                f"usa nova_design con action='resume'.\n"
            )
        except Exception as exc:
            _log.debug("resume_text falló: %r", exc)
            return ""

    def resume(self) -> str:
        """Retoma el proyecto: reabre su escena si la había."""
        proyecto = self.store.recoverable() or self.store.current()
        if proyecto is None:
            return "No tienes ningún diseño a medias."

        self.store.set_current(proyecto.id)
        lineas = [f"Retomamos «{proyecto.name}».", proyecto.describe()]

        blend = Path(proyecto.blend_file or "")
        if blend.exists() and self.settings.enable_blender:
            try:
                self.bridge.ensure(blend_file=str(blend))
                respuesta = self.bridge.send("open_blend", {"path": str(blend)},
                                             timeout=180)
                if respuesta.get("ok"):
                    lineas.append("He reabierto la escena en Blender.")
                    camara = (proyecto.scene_state or {}).get("camera")
                    if camara:
                        self.bridge.send("camera_set", camara, timeout=60)
                        lineas.append("La cámara está como la dejaste.")
            except Exception as exc:
                lineas.append(f"No pude reabrir Blender: {exc}")

        operaciones = proyecto.operations(limit=5)
        if operaciones:
            ultimas = ", ".join(o["action"] for o in operaciones[-3:])
            lineas.append(f"Lo último que hicimos: {ultimas}.")
        return " ".join(lineas)

    # ── Etapa 1: conceptos ────────────────────────────────────────────

    def concepts(self, brief: str, *, count: int = 4, style: str = "",
                 background: bool = True, project=None) -> dict:
        """Genera conceptos. Por defecto, en segundo plano."""
        self.start()
        if not self.settings.enable_designer:
            return {"ok": False, "error": "el Designer está desactivado"}

        proyecto = project or self.project(name=brief[:40] or "diseño")
        if not proyecto.brief:
            self.store.update(proyecto.id, brief=brief)
            proyecto.brief = brief

        from nova.designer import concept

        if not background:
            creados = concept.generate_concepts(proyecto, brief, count=count,
                                                style=style)
            return {"ok": True, "project": proyecto.id,
                    "concepts": [a.path for a in creados]}

        tarea = self.queue.submit(
            "concept", f"{count} concepto(s) de {brief[:60]}",
            concept.generate_concepts, proyecto, brief, count=count, style=style)
        return {"ok": True, "task": tarea.id, "project": proyecto.id,
                "queued": True}

    def refine(self, instruction: str, *, source: str = "", count: int = 1,
               background: bool = True) -> dict:
        """Variante del concepto elegido: «una versión más elegante»."""
        self.start()
        proyecto = self.project(create_if_missing=False)
        if proyecto is None:
            return {"ok": False, "error": "no hay ningún diseño en curso"}

        origen = source or proyecto.selected_concept
        if not origen:
            conceptos = proyecto.concepts()
            if not conceptos:
                return {"ok": False,
                        "error": "todavía no hay conceptos que retocar"}
            origen = conceptos[-1].path

        from nova.designer import concept
        if not background:
            creados = concept.refine_concept(proyecto, origen, instruction,
                                             count=count)
            return {"ok": True, "concepts": [a.path for a in creados]}

        tarea = self.queue.submit(
            "concept", f"variante: {instruction[:60]}",
            concept.refine_concept, proyecto, origen, instruction, count=count)
        return {"ok": True, "task": tarea.id, "queued": True}

    def select_concept(self, which: int | str) -> dict:
        proyecto = self.project(create_if_missing=False)
        if proyecto is None:
            return {"ok": False, "error": "no hay ningún diseño en curso"}
        elegido = proyecto.select_concept(which)
        if elegido is None:
            total = len(proyecto.concepts())
            return {"ok": False,
                    "error": f"no encuentro ese concepto. Tienes {total}."}
        proyecto.record(f"usar concepto {which}", "select_concept",
                        {"path": elegido.path}, True, elegido.label)
        return {"ok": True, "concept": elegido.path, "label": elegido.label}

    # ── Etapa 2: imagen → 3D ──────────────────────────────────────────

    def to_3d(self, *, source: str = "", fmt: str = "glb",
              background: bool = True, import_to_blender: bool = True) -> dict:
        self.start()
        if not self.settings.enable_image_to_3d:
            return {"ok": False, "error": "la conversión a 3D está desactivada"}

        proyecto = self.project(create_if_missing=False)
        if proyecto is None:
            return {"ok": False, "error": "no hay ningún diseño en curso"}

        imagen = source or proyecto.selected_concept
        if not imagen:
            conceptos = proyecto.concepts()
            if not conceptos:
                return {"ok": False,
                        "error": "necesito una imagen o un concepto elegido"}
            imagen = conceptos[-1].path

        from nova.designer import image_to_3d

        def _trabajo(progress=None):
            asset = image_to_3d.image_to_mesh(proyecto, imagen, fmt=fmt,
                                              progress=progress)
            if import_to_blender and self.settings.enable_blender:
                try:
                    if progress:
                        progress(0.92, "abriendo en Blender")
                    self._import_and_capture(proyecto, asset.path)
                except Exception as exc:
                    _log.warning("no pude abrirlo en Blender: %r", exc)
            return asset.path

        if not background:
            return {"ok": True, "model": _trabajo()}

        tarea = self.queue.submit("image_to_3d",
                                  f"modelo 3D de {Path(imagen).name}", _trabajo)
        return {"ok": True, "task": tarea.id, "queued": True}

    def _import_and_capture(self, proyecto, model_path: str) -> str:
        """Importa la malla en Blender, guarda la escena y captura."""
        from nova.designer import viewer

        self.bridge.ensure()
        respuesta = self.bridge.send("import_mesh", {"path": str(model_path)},
                                     timeout=300)
        if not respuesta.get("ok"):
            raise RuntimeError(respuesta.get("error", "importación fallida"))

        blend = self._autosave_scene(proyecto)
        vista = viewer.capture(proyecto, self.bridge, label="modelo")
        proyecto.update_scene(imported=str(model_path), blend=blend)
        return vista

    def _autosave_scene(self, proyecto) -> str:
        """Guarda el .blend del proyecto. Es lo que permite retomarlo mañana."""
        try:
            from nova.designer import paths
            destino = proyecto.blend_file
            if not destino:
                destino = str(paths.output_path("sessions", proyecto.name,
                                                ".blend"))
            respuesta = self.bridge.send("save_blend", {"path": destino},
                                         timeout=120)
            if respuesta.get("ok"):
                proyecto.set_blend_file(destino)
                return destino
        except Exception as exc:
            _log.debug("autoguardado de escena: %r", exc)
        return ""

    # ── Etapa 3: control de Blender por lenguaje natural ──────────────

    def command(self, utterance: str) -> dict:
        """Ejecuta una orden hablada sobre la escena.

        Es el método que atiende «gíralo 45 grados», «aluminio negro» o
        «exporta STL». Devuelve un dict con `say`, que es literalmente lo que
        Flux debe decir.
        """
        self.start()
        if not self.settings.enable_blender:
            return {"ok": False, "say": "El control de Blender está desactivado."}

        from nova.designer.blender_bridge import commands as parser

        orden = parser.parse(utterance)
        if orden is None:
            return {"ok": False, "unparsed": True,
                    "say": ("No he entendido esa orden. Puedo:\n"
                            + parser.vocabulary())}

        proyecto = self.project(create_if_missing=False)
        if proyecto is None:
            return {"ok": False,
                    "say": "Todavía no hay ningún diseño abierto."}

        # Los renders van a la cola: pueden tardar minutos con Cycles y no se
        # puede dejar la conversación esperando.
        if orden.heavy:
            return self._queue_render(proyecto, orden, utterance)

        return self._run_command(proyecto, orden, utterance)

    def _run_command(self, proyecto, orden, utterance: str) -> dict:
        from nova.designer import viewer, exports

        try:
            if orden.action == "export":
                formato = orden.params.get("format", "stl")
                ruta = exports.export(proyecto, formato, bridge=self.bridge)
                return {"ok": True, "path": str(ruta),
                        "say": f"Exportado a {formato.upper()}: {ruta.name}"}

            self.bridge.ensure()
            respuesta = self.bridge.send(orden.action, orden.params, timeout=300)
        except Exception as exc:
            proyecto.record(utterance, orden.action, orden.params, False, str(exc))
            return {"ok": False, "say": f"No pude hacerlo: {exc}"}

        if not respuesta.get("ok"):
            error = respuesta.get("error", "sin detalle")
            proyecto.record(utterance, orden.action, orden.params, False, error)
            return {"ok": False, "say": f"No pude hacerlo: {error}"}

        proyecto.record(utterance, orden.action, orden.params, True,
                        orden.description)

        # El estado que permite reconstruir la escena mañana.
        if respuesta.get("camera"):
            proyecto.update_scene(camera=respuesta["camera"])
        if orden.action == "material_set":
            proyecto.update_scene(material=respuesta.get("material"))
        if orden.action == "lighting_set":
            proyecto.update_scene(lighting=respuesta.get("lighting"))

        vista = viewer.capture(proyecto, self.bridge, label=orden.action)
        if orden.action in ("import_mesh", "object_scale", "object_thickness",
                            "object_bevel", "explode_view", "object_separate"):
            self._autosave_scene(proyecto)

        return {"ok": True, "say": f"Hecho, {orden.description}.",
                "preview": vista, "detail": respuesta}

    def _queue_render(self, proyecto, orden, utterance: str) -> dict:
        from nova.designer import paths

        destino = paths.output_path("renders", f"{proyecto.name}-render", ".png")
        params = dict(orden.params)
        params["path"] = str(destino)

        def _trabajo(progress=None):
            if progress:
                progress(0.1, "preparando el render")
            self.bridge.ensure()
            respuesta = self.bridge.send("render", params, timeout=1800)
            if not respuesta.get("ok"):
                raise RuntimeError(respuesta.get("error", "render fallido"))
            proyecto.add_asset("render", str(destino), label=orden.description,
                               engine=respuesta.get("engine"),
                               seconds=respuesta.get("seconds"))
            proyecto.record(utterance, "render", params, True,
                            f"{destino.name} en {respuesta.get('seconds')}s")
            return str(destino)

        tarea = self.queue.submit("render", orden.description, _trabajo)
        return {"ok": True, "task": tarea.id, "queued": True,
                "say": f"Voy con el {orden.description}. Te aviso al terminar."}

    def open_blender(self, *, headless: bool = False) -> dict:
        """Abre Blender con el modelo actual, si lo hay."""
        self.start()
        if not self.settings.enable_blender:
            return {"ok": False, "error": "Blender está desactivado (.env)"}
        try:
            proyecto = self.project(create_if_missing=False)
            blend = Path(proyecto.blend_file) if proyecto and proyecto.blend_file else None
            resultado = self.bridge.start(
                headless=headless,
                blend_file=str(blend) if blend and blend.exists() else None)
            if (proyecto and proyecto.current_model
                    and not (blend and blend.exists())):
                self._import_and_capture(proyecto, proyecto.current_model)
            return resultado
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    # ── Tareas ────────────────────────────────────────────────────────

    def task_status(self, task_id: str = "") -> dict:
        if task_id:
            tarea = self.queue.get(task_id)
            if tarea is None:
                return {"ok": False, "error": f"no tengo la tarea {task_id}"}
            return {"ok": True, **tarea.as_dict()}
        activas = [t.as_dict() for t in self.queue.list(only_active=True)]
        recientes = [t.as_dict() for t in self.queue.list(limit=5)]
        return {"ok": True, "active": activas, "recent": recientes}

    def say_tasks(self) -> str:
        """Estado de la cola, en una frase."""
        activas = self.queue.list(only_active=True)
        if not activas:
            ultimas = self.queue.list(limit=3)
            if not ultimas:
                return "No tengo nada en la cola."
            return "No hay nada en marcha. Lo último: " + \
                   "; ".join(t.describe() for t in ultimas)
        return "En marcha: " + "; ".join(t.describe() for t in activas)

    # ── Diagnóstico ───────────────────────────────────────────────────

    def status(self) -> dict:
        from nova.designer import image_to_3d, viewer
        from nova.designer.concept import service as concept_service
        from nova.designer import paths

        proyecto = self.store.current()
        info: dict[str, Any] = {
            "enabled": self.settings.enable_designer,
            "started": self._started,
            "project": proyecto.as_dict() if proyecto else None,
            "queue": self.queue.stats(),
            "projects": self.store.stats(),
            "disk": paths.disk_usage(),
            "viewer": viewer.viewer_status(),
        }
        for clave, getter in (("concept", concept_service.status),
                              ("image_to_3d", image_to_3d.status),
                              ("blender", self.bridge.stats)):
            try:
                info[clave] = getter()
            except Exception as exc:
                info[clave] = {"error": str(exc)}
        return info

    def doctor(self) -> str:
        """Diagnóstico legible, en el estilo de `nova.doctor()`."""
        lineas = ["═" * 58, "  FLUX DESIGNER — DIAGNÓSTICO", "═" * 58]
        info = self.status()

        if not info.get("enabled"):
            lineas.append("\n  El Designer está desactivado (ENABLE_DESIGNER=false)")
            return "\n".join(lineas + ["═" * 58])

        concepto = info.get("concept", {})
        activo = concepto.get("activo") or {}
        lineas.append("\n[CONCEPTOS — etapa 1]")
        if activo:
            lineas.append(f"  ✓ {activo.get('backend','?')} en {activo.get('url','?')} "
                          f"({activo.get('device','?')}) — {activo.get('model','?')}")
        else:
            lineas.append(f"  ✗ ningún generador activo")
            lineas.append(f"    externo: {concepto.get('externo','?')} · "
                          f"propio: {concepto.get('propio','?')}")
            modelo = Path(str(concepto.get("modelo", ""))).expanduser()
            lineas.append(f"    checkpoint {'✓' if modelo.exists() else '✗'} {modelo}")

        tres_d = info.get("image_to_3d", {})
        lineas.append("\n[IMAGEN → 3D — etapa 2]")
        lineas.append(f"  {'✓' if tres_d.get('python_ok') else '✗'} intérprete: {tres_d.get('python','?')}")
        lineas.append(f"  {'✓' if tres_d.get('triposr_ok') else '✗'} TripoSR: {tres_d.get('triposr','?')}")

        blender = info.get("blender", {})
        lineas.append("\n[BLENDER — etapa 3]")
        lineas.append(f"  {'✓ abierto' if blender.get('running') else '· cerrado'} "
                      f"— {blender.get('url','?')}")
        lineas.append(f"  binario: {blender.get('blender','?')}")

        visor = info.get("viewer", {})
        lineas.append("\n[VISOR — etapa 4]")
        lineas.append(f"  captura automática: {'sí' if visor.get('autocapture') else 'no'}")
        lineas.append(f"  visor WebGL: {'activo' if visor.get('webgl_enabled') else 'desactivado'}"
                      f"{'' if visor.get('three_js_ok') else ' (falta three.js local)'}")

        proyecto = info.get("project")
        lineas.append("\n[PROYECTO — etapa 5]")
        if proyecto:
            lineas.append(f"  «{proyecto['name']}» · {len(proyecto.get('concepts', []))} conceptos"
                          f"{' · con malla' if proyecto.get('current_model') else ''}")
        else:
            lineas.append("  ninguno en curso")
        proyectos = info.get("projects", {})
        lineas.append(f"  guardados: {proyectos.get('proyectos', 0)} "
                      f"({proyectos.get('activos', 0)} activos, "
                      f"{proyectos.get('archivos', 0)} archivos)")

        cola = info.get("queue", {})
        lineas.append("\n[COLA — etapa 6]")
        lineas.append(f"  {cola.get('workers', 0)} worker(s), "
                      f"{cola.get('queued', 0)} en espera · {cola.get('por_estado', {})}")

        disco = info.get("disk", {})
        total = sum(v.get("bytes", 0) for v in disco.values() if v.get("bytes", 0) > 0)
        lineas.append(f"\n[DISCO]  {total / 1e6:.1f} MB en data/designer/")

        return "\n".join(lineas + ["", "═" * 58])


_designer: Designer | None = None
_designer_lock = threading.Lock()


def get_designer() -> Designer:
    global _designer
    if _designer is not None:
        return _designer
    with _designer_lock:
        if _designer is None:
            _designer = Designer()
    return _designer
