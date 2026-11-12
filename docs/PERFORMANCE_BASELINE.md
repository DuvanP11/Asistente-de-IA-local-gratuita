# Línea base de rendimiento y verificación — NovaCode

Fecha de medición: 2026-11-02
Entorno: macOS (darwin), Python 3.14.6, pytest 9.1.1, Ollama en `http://localhost:11434`.

Este documento fija los números **medidos** antes de cualquier cambio. Cualquier
mejora o regresión posterior se compara contra esta tabla.

---

## 1. Pruebas

| Medición | Comando | Resultado |
|---|---|---|
| Suite de NovaCode | `.venv/bin/python -m pytest tests/test_novacode.py -q` | **58 passed** en 0.44 s (0.70 s en frío) |
| Suite completa del repo (fase 0 real) | `.venv/bin/python -m pytest tests -q` | **565 passed**, 13 warnings, **114.89 s** |
| Núcleo NovaCode (4 archivos) | `.venv/bin/python -m pytest tests/test_novacode.py tests/test_novacode_config.py tests/test_novacode_permissions.py tests/test_novacode_permisos_wiring.py -q` | **177 passed** en 1.0 s |
| Fallos | — | 0 |

Prueba más lenta de NovaCode: `tests/test_novacode.py::TestLanzador::test_avisa_si_no_encuentra_el_venv` (0.22 s).

Warnings conocidos (no bloquean): deprecación de `httpx` en `starlette.testclient`
(afecta a `tests/test_healing.py`) y `FutureWarning` de `insightface`
(afecta a `tests/test_nova_vision.py`).

Reproducir:

```bash
cd <carpeta-del-proyecto>
.venv/bin/python -m pytest tests/test_novacode.py -q --durations=5
/usr/bin/time -p .venv/bin/python -m pytest tests -q
```

## 2. Tamaño del código

| Componente | Tamaño |
|---|---|
| `nova/` | 2.5 MB |
| `tests/` | 896 KB (10 archivos, 4027 líneas) |
| `nova/novacode/` | 3975 líneas en 11 archivos |
| `tests/test_novacode.py` | 570 líneas |

Desglose de `nova/novacode/`: `tools.py` 577, `agent.py` 363, `mascota.py` 333,
`session.py` 326, `protocol.py` 258, `render.py` 229, `commands.py` 228,
`cli.py` 116, `__init__.py` 33.

## 3. Parámetros que gobiernan el comportamiento (verificados en código)

| Parámetro | Valor | Archivo |
|---|---|---|
| `MAX_VUELTAS` | 12 herramientas por turno | `nova/novacode/agent.py:33` |
| `CHARS_POR_TOKEN` | 3.6 | `nova/novacode/session.py:39` |
| `num_ctx` de Ollama | 8192 | `nova/settings.py` |
| `MAX_SALIDA` (resultado de herramienta) | 12 000 caracteres | `nova/novacode/tools.py:34` |
| `MAX_LINEAS_LEER` | 900 líneas por lectura | `nova/novacode/tools.py:35` |
| Timeout de `ejecutar` | 180 s | `nova/novacode/tools.py:~551` |
| Reintentos HTTP de Ollama | `retries` + backoff 0.5 s / 1 s / 2 s, solo fallos de red | `nova/brain/ollama_client.py:88-120` |

## 4. Modelos disponibles en el entorno

Verificado contra `GET http://localhost:11434/api/tags` (HTTP 200):
`llama3.1:latest`, `qwen2.5-coder:7b`, `nomic-embed-text:latest`, `qwen3:14b`.

Configuración por defecto en `nova/settings.py`: `ollama_model="qwen3:14b"`,
`ollama_code_model="qwen2.5-coder:7b"`, `ollama_num_ctx=8192`.

## 5. Referencia de OpenCode (para comparar escala, no rendimiento)

Clon superficial de `anomalyco/opencode` (rama `dev`, versión 2.2.5, MIT):
261 MB, 9252 archivos. TypeScript por paquetes: `core` 869, `ai` 460,
`tui` 257, `cli` 198, `server` 104, `plugin` 95, `protocol` 52 archivos `.ts`.

No se ha ejecutado la suite de OpenCode en este equipo; no hay medición de su
rendimiento y no debe citarse ninguna.

## 6. Medición real contra Ollama

Comando de latencia (3 repeticiones por modelo):

```bash
.venv/bin/python scripts/medir_fase0.py --skip-parser-synthetic --skip-startup \
  --skip-generated-parser --save-json /tmp/fase0-latencia.json
```

`GET http://localhost:11434/api/tags` devolvió HTTP 200 y estos modelos:
`llama3.1:latest`, `qwen2.5-coder:7b`, `nomic-embed-text:latest`, `qwen3:14b`.
La tarea fija pidió inspeccionar `nova/novacode/protocol.py` y
`nova/novacode/session.py`, proponer un cambio seguro en `session.py` e indicar
una prueba focalizada; no ejecutó cambios reales.

| Modelo | Mediana ms | Peor caso ms | `prompt_eval_count` | `eval_count` | Estado |
|---|---:|---:|---|---|---|
| `qwen2.5-coder:7b` | **6028.354** | **8827.068** | 99, 99, 99 | 121, 121, 121 | OK |
| `qwen3:14b` | **41845.903** | **44832.600** | 80, 80, 80 | 405, 405, 405 | OK |

Comando ejecutado para el parser generado (20 respuestas por modelo):

```bash
.venv/bin/python scripts/medir_fase0.py --save-json /tmp/fase0-real.json
```

| Modelo | Casos | Correctas | Tasa | Estado |
|---|---:|---:|---:|---|
| `qwen2.5-coder:7b` | 20 | 20 | **100%** | OK |
| `qwen3:14b` | 20 | 20 | **100%** | OK |
| `llama3.1:latest` | 20 | 0 | **0%** | OK; no extrajo la llamada esperada |
| `nomic-embed-text:latest` | — | — | — | **No aplicable**: embeddings |

La medición usa `/api/chat` y separa generación del modelo de la ejecución de
herramientas; no declara medido el `turno()` completo ni el coste de poda.

## 6-bis. Medición reproducible de fase 0 ejecutada

Comando: `.venv/bin/python scripts/medir_fase0.py` (Python 3.14.6, 2026-11-02).
El parser se midió contra 20 respuestas sintéticas locales, no contra modelos.
El arranque ejecutó `python -m nova.novacode.cli --help` tres veces.

| Medición | Resultado observado |
|---|---|
| Parser sintético, 20 casos | 20 aciertos; tasa 1.0; 0.089334 ms en la corrida |
| Arranque `--help`, 3 corridas | mediana 46.821 ms; peor 46.999 ms |

La latencia de `turno()` de punta a punta y el coste de poda siguen fuera de
esta medición; la generación HTTP, contadores de Ollama y parser generado sí
quedaron medidos.

## 7. Verificación de fase 1.4

Estas son pruebas de corrección, no una medición de latencia de modelo ni de
tokens reales:

| Medición | Comando | Resultado |
|---|---|---|
| Compactación focalizada | `.venv/bin/python -m pytest tests/test_novacode_compactacion.py -q` | **6 passed** en 0.07 s |
| Suite completa después de compactación | `.venv/bin/python -m pytest tests -q` | **546 passed**, 13 warnings, **67.83 s** |
