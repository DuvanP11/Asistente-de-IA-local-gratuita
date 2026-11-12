#!/usr/bin/env python3
"""Mediciones reproducibles de la fase 0 de NovaCode.

Además de las medidas locales, este script consulta Ollama directamente por
HTTP. Las llamadas caras son opt-out mediante ``--skip-latency`` y
``--skip-generated-parser``. Un error de Ollama se conserva en el JSON de
salida; nunca se convierte en un resultado exitoso.
"""

from __future__ import annotations

import argparse
import json
import statistics
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

RAIZ = Path(__file__).resolve().parents[1]
if str(RAIZ) not in sys.path:
    sys.path.insert(0, str(RAIZ))

OLLAMA = "http://localhost:11434"
REPETICIONES_LATENCIA = 3
REPETICIONES_PARSER = 20
MODELOS_LATENCIA = ("qwen2.5-coder:7b", "qwen3:14b")
MODELOS_PARSER = ("qwen2.5-coder:7b", "qwen3:14b", "llama3.1")
MODELO_NO_GENERATIVO = "nomic-embed-text"
TAREA_FIJA = (
    "En un proyecto NovaCode, inspecciona nova/novacode/protocol.py y "
    "nova/novacode/session.py, propone un cambio pequeño y seguro en "
    "nova/novacode/session.py, y termina indicando qué prueba focalizada "
    "ejecutarías. No hagas cambios reales. Responde de forma concisa."
)
PROMPT_PARSER = (
    "Responde únicamente con este bloque de protocolo, sin Markdown ni texto "
    "adicional: <tool>{\"name\":\"leer\",\"args\":"
    "{\"ruta\":\"nova/novacode/protocol.py\"}}</tool>"
)


def medir_parser() -> dict[str, Any]:
    from nova.novacode import protocol

    casos = []
    for i in range(10):
        casos.append((f'<tool>{{"name":"leer","args":{{"ruta":"a{i}.py"}}}}</tool>', True))
        casos.append((f'<tool>{{"name":"leer",,,"ruta":"a{i}.py"}}</tool>', False))
    inicio = time.perf_counter()
    correctos = sum(bool(protocol.extraer(texto)) == esperado for texto, esperado in casos)
    transcurrido_ms = (time.perf_counter() - inicio) * 1000
    return {"casos": len(casos), "aciertos": correctos,
            "tasa": correctos / len(casos), "milisegundos": transcurrido_ms}


def medir_arranque() -> dict[str, Any]:
    tiempos = []
    for _ in range(3):
        inicio = time.perf_counter()
        resultado = subprocess.run(
            [sys.executable, "-m", "nova.novacode.cli", "--help"],
            cwd=RAIZ, capture_output=True, text=True, check=False)
        tiempos.append((time.perf_counter() - inicio) * 1000)
        if resultado.returncode != 0:
            raise RuntimeError(resultado.stderr[-500:])
    return {"repeticiones": len(tiempos), "milisegundos": tiempos,
            "mediana_milisegundos": statistics.median(tiempos),
            "peor_milisegundos": max(tiempos)}


def consultar_tags(session, timeout: float) -> dict[str, Any]:
    """Consulta la disponibilidad real de Ollama y devuelve la respuesta cruda."""
    try:
        response = session.get(f"{OLLAMA}/api/tags", timeout=timeout)
        response.raise_for_status()
        data = response.json()
        modelos = [m.get("name", "") for m in data.get("models", [])]
        return {"disponible": True, "http_status": response.status_code,
                "modelos": modelos}
    except Exception as exc:
        return {"disponible": False, "error": f"{type(exc).__name__}: {exc}"}


def resolver_modelo(disponibles: list[str], solicitado: str) -> str | None:
    if solicitado in disponibles:
        return solicitado
    base = solicitado.split(":", 1)[0]
    return next((modelo for modelo in disponibles if modelo.split(":", 1)[0] == base), None)


def respuesta_generacion(session, modelo: str, prompt: str, timeout: float) -> dict[str, Any]:
    inicio = time.perf_counter()
    response = session.post(
        f"{OLLAMA}/api/chat",
        json={
            "model": modelo,
            "messages": [{"role": "user", "content": prompt}],
            "stream": False,
            "options": {"temperature": 0, "num_ctx": 8192},
        },
        timeout=timeout,
    )
    response.raise_for_status()
    data = response.json()
    return {
        "latencia_milisegundos": (time.perf_counter() - inicio) * 1000,
        "texto": (data.get("message") or {}).get("content", ""),
        "prompt_eval_count": data.get("prompt_eval_count"),
        "eval_count": data.get("eval_count"),
    }


def medir_latencia(session, disponibles: list[str], timeout: float) -> dict[str, Any]:
    salida: dict[str, Any] = {"repeticiones": REPETICIONES_LATENCIA, "tarea": TAREA_FIJA,
                              "modelos": {}}
    for solicitado in MODELOS_LATENCIA:
        modelo = resolver_modelo(disponibles, solicitado)
        registro: dict[str, Any] = {"modelo_solicitado": solicitado, "repeticiones": []}
        if modelo is None:
            registro.update({"estado": "error", "error": "modelo no disponible en /api/tags"})
            salida["modelos"][solicitado] = registro
            continue
        registro["modelo_usado"] = modelo
        for numero in range(1, REPETICIONES_LATENCIA + 1):
            try:
                medicion = respuesta_generacion(session, modelo, TAREA_FIJA, timeout)
                medicion["repeticion"] = numero
                registro["repeticiones"].append({k: v for k, v in medicion.items() if k != "texto"})
            except Exception as exc:
                registro["repeticiones"].append({"repeticion": numero, "estado": "error",
                                                  "error": f"{type(exc).__name__}: {exc}"})
        latencias = [r["latencia_milisegundos"] for r in registro["repeticiones"]
                     if "latencia_milisegundos" in r]
        registro["estado"] = "ok" if len(latencias) == REPETICIONES_LATENCIA else "error"
        if latencias:
            registro["mediana_milisegundos"] = statistics.median(latencias)
            registro["peor_milisegundos"] = max(latencias)
        salida["modelos"][solicitado] = registro
    return salida


def parser_correcto(texto: str) -> bool:
    from nova.novacode import protocol
    llamadas = protocol.extraer(texto)
    return (len(llamadas) == 1 and llamadas[0].nombre == "leer"
            and llamadas[0].args.get("ruta") == "nova/novacode/protocol.py")


def medir_parser_modelos(session, disponibles: list[str], timeout: float) -> dict[str, Any]:
    salida: dict[str, Any] = {"repeticiones": REPETICIONES_PARSER, "modelos": {}}
    for solicitado in (*MODELOS_PARSER, MODELO_NO_GENERATIVO):
        registro: dict[str, Any] = {"modelo_solicitado": solicitado}
        if solicitado == MODELO_NO_GENERATIVO:
            registro.update({"estado": "no_aplicable", "motivo": "modelo de embeddings; no genera respuestas"})
            salida["modelos"][solicitado] = registro
            continue
        modelo = resolver_modelo(disponibles, solicitado)
        if modelo is None:
            registro.update({"estado": "error", "error": "modelo no disponible en /api/tags",
                             "correctas": 0, "casos": 0})
            salida["modelos"][solicitado] = registro
            continue
        correctas = 0
        errores = []
        for numero in range(1, REPETICIONES_PARSER + 1):
            try:
                medicion = respuesta_generacion(session, modelo, PROMPT_PARSER, timeout)
                correcto = parser_correcto(medicion["texto"])
                correctas += int(correcto)
            except Exception as exc:
                correcto = False
                errores.append({"repeticion": numero, "error": f"{type(exc).__name__}: {exc}"})
        registro.update({"modelo_usado": modelo, "casos": REPETICIONES_PARSER,
                         "correctas": correctas,
                         "tasa": correctas / REPETICIONES_PARSER,
                         "estado": "ok" if not errores else "error_parcial"})
        if errores:
            registro["errores"] = errores
        salida["modelos"][solicitado] = registro
    return salida


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--parser", action="store_true", help="solo parser sintético (compatibilidad)")
    parser.add_argument("--startup", action="store_true", help="solo arranque (compatibilidad)")
    parser.add_argument("--skip-startup", action="store_true")
    parser.add_argument("--skip-parser-synthetic", action="store_true")
    parser.add_argument("--skip-latency", action="store_true")
    parser.add_argument("--skip-generated-parser", action="store_true")
    parser.add_argument("--skip-expensive", action="store_true",
                        help="omite latencia y parser generado")
    parser.add_argument("--save-json", metavar="RUTA", help="guarda el resultado JSON además de imprimirlo")
    parser.add_argument("--ollama-timeout", type=float, default=300.0)
    args = parser.parse_args()

    solo_legacy = args.parser or args.startup
    medir_sintetico = args.parser or (not solo_legacy and not args.skip_parser_synthetic)
    medir_startup = args.startup or (not solo_legacy and not args.skip_startup)
    medir_real = not solo_legacy and not args.skip_expensive
    salida: dict[str, Any] = {"python": sys.version.split()[0], "ollama_url": OLLAMA}
    import requests
    session = requests.Session()
    tags = consultar_tags(session, args.ollama_timeout)
    salida["ollama"] = tags
    disponibles = tags.get("modelos", [])
    if medir_sintetico:
        salida["parser_sintetico"] = medir_parser()
    if medir_startup:
        salida["arranque_help"] = medir_arranque()
    if medir_real:
        if not tags["disponible"]:
            salida["latencia_ollama"] = {"estado": "error", "error": tags["error"]}
            salida["parser_modelos"] = {"estado": "error", "error": tags["error"]}
        else:
            if not args.skip_latency:
                salida["latencia_ollama"] = medir_latencia(session, disponibles, args.ollama_timeout)
            if not args.skip_generated_parser:
                salida["parser_modelos"] = medir_parser_modelos(session, disponibles, args.ollama_timeout)
    texto = json.dumps(salida, ensure_ascii=False, indent=2)
    print(texto)
    if args.save_json:
        Path(args.save_json).write_text(texto + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
