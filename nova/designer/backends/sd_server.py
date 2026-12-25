#!/usr/bin/env python3
"""
Servidor de conceptos compatible con la API de Stable Diffusion WebUI.

**Este archivo NO se ejecuta con el Python de Flux.** Corre en el intérprete
del Designer (`DESIGNER_PYTHON`, por defecto `~/.nova-designer/designer-venv`),
que es donde vive torch. Esa separación es el punto: Flux nunca importa torch,
así que una actualización de PyTorch no puede romper el asistente, y el venv
de Flux sigue siendo el que era.

Por qué existe teniendo A1111 como referencia. La instalación de AUTOMATIC1111
depende de clonar `Stability-AI/stablediffusion`, que ya no existe en GitHub
(404): una instalación limpia hoy no termina. En lugar de encadenar a Flux a
un árbol de dependencias roto, se sirve **el mismo contrato HTTP** con
diffusers por debajo:

    POST /sdapi/v1/txt2img     {prompt, negative_prompt, steps, width, ...}
    POST /sdapi/v1/img2img     + {init_images: [base64], denoising_strength}
    GET  /sdapi/v1/options     {sd_model_checkpoint, ...}
    GET  /sdapi/v1/progress

Esa API es la que implementan también Forge, reForge y SD.Next. El cliente de
Flux (`nova/designer/concept/client.py`) no distingue: si el usuario levanta
A1111 en el 7860, lo usa igual y este servidor no hace falta.

Uso:
    designer-venv/bin/python sd_server.py --model ruta.safetensors --port 7861
"""

# OJO: sin `from __future__ import annotations`, por el mismo motivo que
# `nova/api/server.py` lo evita: con él las anotaciones quedan como texto y
# FastAPI las resuelve en el espacio de nombres del MÓDULO. Como los modelos
# pydantic se declaran dentro de `build_app()`, no los encontraría y todos los
# endpoints responderían 422 «field required: body».

import argparse
import base64
import io
import logging
import os
import sys
import threading
import time
from typing import Any, Optional

logging.basicConfig(
    level=os.environ.get("SD_SERVER_LOG", "INFO"),
    format="%(asctime)s | %(levelname)-7s | sd_server | %(message)s",
)
log = logging.getLogger("sd_server")

# Estado del proceso. Un solo pipeline: cargar dos modelos de 4 GB en un
# portátil es la vía rápida a que el sistema empiece a paginar.
_pipe_txt = None
_pipe_img = None
_model_path = ""
_device = "cpu"
_dtype = None
_load_lock = threading.Lock()
_progress = {"active": False, "step": 0, "total": 0, "job": ""}


def _pick_device() -> tuple[str, Any]:
    """Elige dispositivo y precisión.

    En Apple Silicon, MPS con float16 es ~4× más rápido que CPU y cabe en
    memoria unificada. En CPU se usa float32 porque float16 en CPU no está
    acelerado y además da NaN con algunos schedulers.
    """
    import torch

    if torch.backends.mps.is_available():
        return "mps", torch.float16
    if torch.cuda.is_available():
        return "cuda", torch.float16
    return "cpu", torch.float32


def _load_pipeline(kind: str = "txt2img"):
    """Carga el pipeline la primera vez que se necesita.

    Perezoso a propósito: arrancar el servidor cuesta menos de un segundo y no
    toca el disco. Los 4 GB del checkpoint solo se leen cuando de verdad se va
    a generar algo, que puede ser nunca en una sesión donde el usuario solo
    mueve la cámara de Blender.
    """
    global _pipe_txt, _pipe_img, _device, _dtype

    with _load_lock:
        if kind == "txt2img" and _pipe_txt is not None:
            return _pipe_txt
        if kind == "img2img" and _pipe_img is not None:
            return _pipe_img

        import torch
        from diffusers import (StableDiffusionPipeline,
                               StableDiffusionImg2ImgPipeline,
                               DPMSolverMultistepScheduler)

        _device, _dtype = _pick_device()
        log.info("Cargando %s en %s (%s)…", _model_path, _device, _dtype)
        inicio = time.time()

        if kind == "img2img" and _pipe_txt is not None:
            # Reutilizar los pesos ya cargados en vez de leer otros 4 GB: los
            # dos pipelines comparten UNet, VAE y text encoder.
            _pipe_img = StableDiffusionImg2ImgPipeline(**_pipe_txt.components)
            _pipe_img.set_progress_bar_config(disable=True)
            return _pipe_img

        clase = (StableDiffusionImg2ImgPipeline if kind == "img2img"
                 else StableDiffusionPipeline)
        pipe = clase.from_single_file(
            _model_path,
            torch_dtype=_dtype,
            safety_checker=None,       # local, y da falsos positivos con objetos
            requires_safety_checker=False,
        )
        # DPM++ 2M: buena calidad con 20-25 pasos, que es la diferencia entre
        # esperar 40 s o dos minutos por concepto en este equipo.
        pipe.scheduler = DPMSolverMultistepScheduler.from_config(
            pipe.scheduler.config)
        pipe = pipe.to(_device)
        pipe.set_progress_bar_config(disable=True)
        try:
            pipe.enable_attention_slicing()   # menos pico de RAM en MPS
        except Exception:
            pass

        log.info("Modelo cargado en %.1fs", time.time() - inicio)
        if kind == "img2img":
            _pipe_img = pipe
        else:
            _pipe_txt = pipe
        return pipe


def _encode(image) -> str:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def _decode(data: str):
    from PIL import Image
    raw = data.split(",", 1)[-1] if data.startswith("data:") else data
    return Image.open(io.BytesIO(base64.b64decode(raw))).convert("RGB")


def build_app():
    from fastapi import FastAPI
    from pydantic import BaseModel, Field

    app = FastAPI(title="Flux Designer — SD API", version="1.0.0")

    class Txt2ImgIn(BaseModel):
        prompt: str = ""
        negative_prompt: str = ""
        steps: int = Field(default=25, ge=1, le=150)
        width: int = Field(default=512, ge=64, le=2048)
        height: int = Field(default=512, ge=64, le=2048)
        cfg_scale: float = 7.5
        batch_size: int = Field(default=1, ge=1, le=8)
        n_iter: int = Field(default=1, ge=1, le=8)
        seed: int = -1
        sampler_name: Optional[str] = None      # se acepta y se ignora
        override_settings: Optional[dict] = None

    class Img2ImgIn(Txt2ImgIn):
        init_images: list[str] = Field(default_factory=list)
        denoising_strength: float = Field(default=0.6, ge=0.0, le=1.0)

    def _generator(seed: int):
        import torch
        if seed is None or seed < 0:
            return None, -1
        # El generador va SIEMPRE en CPU: en MPS, torch.Generator(device="mps")
        # no acepta manual_seed en todas las versiones y la reproducibilidad
        # era justo el motivo de pedir una semilla.
        return torch.Generator(device="cpu").manual_seed(int(seed)), int(seed)

    def _callback(total: int, job: str):
        _progress.update({"active": True, "step": 0, "total": total, "job": job})

        def _on_step(pipe, step_index, timestep, callback_kwargs):
            _progress["step"] = step_index + 1
            return callback_kwargs

        return _on_step

    @app.get("/internal/ping")
    async def ping():
        # El dispositivo se consulta aunque no haya modelo cargado: quien
        # pregunta quiere saber si va a generar en MPS o en CPU *antes* de
        # esperar dos minutos, no después.
        dispositivo = _device if _pipe_txt is not None else _pick_device()[0]
        return {"ok": True, "server": "nova-designer-sd",
                "model": os.path.basename(_model_path),
                "device": dispositivo, "loaded": _pipe_txt is not None}

    @app.get("/sdapi/v1/options")
    async def options():
        return {"sd_model_checkpoint": os.path.basename(_model_path),
                "samples_format": "png"}

    @app.get("/sdapi/v1/progress")
    async def progress():
        total = _progress.get("total") or 1
        return {"progress": round(_progress.get("step", 0) / total, 3),
                "state": {"job": _progress.get("job", ""),
                          "sampling_step": _progress.get("step", 0),
                          "sampling_steps": _progress.get("total", 0)},
                "active": _progress.get("active", False)}

    @app.post("/sdapi/v1/txt2img")
    async def txt2img(body: Txt2ImgIn):
        import anyio

        def _run():
            pipe = _load_pipeline("txt2img")
            generator, seed = _generator(body.seed)
            total = body.batch_size * body.n_iter
            imagenes = []
            for iteration in range(body.n_iter):
                salida = pipe(
                    prompt=[body.prompt] * body.batch_size,
                    negative_prompt=[body.negative_prompt] * body.batch_size,
                    num_inference_steps=body.steps,
                    guidance_scale=body.cfg_scale,
                    width=body.width - body.width % 8,
                    height=body.height - body.height % 8,
                    generator=generator,
                    callback_on_step_end=_callback(body.steps, "txt2img"),
                )
                imagenes.extend(salida.images)
            _progress.update({"active": False})
            return imagenes, seed, total

        try:
            imagenes, seed, total = await anyio.to_thread.run_sync(_run)
        except Exception as exc:
            _progress.update({"active": False})
            log.exception("txt2img falló")
            return {"images": [], "error": f"{type(exc).__name__}: {exc}"}

        return {
            "images": [_encode(i) for i in imagenes],
            "parameters": body.model_dump(),
            "info": f'{{"seed": {seed}, "device": "{_device}", "count": {total}}}',
        }

    @app.post("/sdapi/v1/img2img")
    async def img2img(body: Img2ImgIn):
        import anyio

        if not body.init_images:
            return {"images": [], "error": "img2img necesita init_images"}

        def _run():
            pipe = _load_pipeline("img2img")
            generator, seed = _generator(body.seed)
            inicial = _decode(body.init_images[0])
            # Redimensionar a múltiplo de 8: el VAE trabaja en bloques de 8 px
            # y un tamaño impar revienta con un error críptico de shapes.
            ancho = (body.width or inicial.width) - (body.width or inicial.width) % 8
            alto = (body.height or inicial.height) - (body.height or inicial.height) % 8
            inicial = inicial.resize((ancho, alto))
            salida = pipe(
                prompt=[body.prompt] * body.batch_size,
                negative_prompt=[body.negative_prompt] * body.batch_size,
                image=inicial,
                strength=body.denoising_strength,
                num_inference_steps=body.steps,
                guidance_scale=body.cfg_scale,
                generator=generator,
                callback_on_step_end=_callback(body.steps, "img2img"),
            )
            _progress.update({"active": False})
            return salida.images, seed

        try:
            imagenes, seed = await anyio.to_thread.run_sync(_run)
        except Exception as exc:
            _progress.update({"active": False})
            log.exception("img2img falló")
            return {"images": [], "error": f"{type(exc).__name__}: {exc}"}

        return {
            "images": [_encode(i) for i in imagenes],
            "parameters": body.model_dump(exclude={"init_images"}),
            "info": f'{{"seed": {seed}, "device": "{_device}"}}',
        }

    return app


def main() -> int:
    global _model_path

    parser = argparse.ArgumentParser(description="Servidor SD local para Flux")
    parser.add_argument("--model", required=True, help="ruta al .safetensors")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=7861)
    parser.add_argument("--preload", action="store_true",
                        help="carga el modelo al arrancar en vez de al primer uso")
    args = parser.parse_args()

    _model_path = os.path.abspath(os.path.expanduser(args.model))
    if not os.path.exists(_model_path):
        log.error("no existe el checkpoint: %s", _model_path)
        return 2

    if args.host not in ("127.0.0.1", "localhost", "::1"):
        # Mismo criterio que la API de Flux: esto genera imágenes con la CPU
        # del usuario, no se publica en la red por descuido.
        log.warning("host %r no es local; se fuerza 127.0.0.1", args.host)
        args.host = "127.0.0.1"

    if args.preload:
        _load_pipeline("txt2img")

    import uvicorn
    log.info("Servidor de conceptos en http://%s:%d", args.host, args.port)
    uvicorn.run(build_app(), host=args.host, port=args.port,
                log_level="warning", access_log=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
