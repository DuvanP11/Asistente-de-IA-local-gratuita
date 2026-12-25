# AGENTS.md — reglas para agentes en este repositorio

Este archivo aplica a cualquier agente (humano o IA) que trabaje en
`Asistente-de-IA-local-gratuita` / FluxCode.

## Contexto mínimo antes de tocar código

1. Leer `PROJECT_STATUS.md` (estado real del proyecto).
2. Leer `docs/ARCHITECTURE.md` (qué hace cada módulo y qué no se debe cambiar).
3. Si la tarea es de paridad con OpenCode, leer la fila correspondiente de
   `docs/OPENCODE_PARITY.md` y la fase en `docs/IMPLEMENTATION_PLAN.md`.

## Reglas duras

- **No revertir ni sobrescribir trabajo del usuario sin permiso.** Antes de tocar un archivo,
  mira `git status`: si hay cambios que no son tuyos, no los pises.
- **No reescribir el motor.** `protocol.py` es el activo más probado (parser
  tolerante del formato `<tool>{...}</tool>`); no se toca sin una razón concreta y
  pruebas que lo respalden.
- **No copiar la arquitectura TypeScript/Effect de OpenCode.** Se copian contratos
  y comportamiento; el diseño interno es Python.
- **No añadir dependencias** sin justificarlo y sin comprobar que ya existe algo en
  `nova/` que lo resuelva (`brain/`, `security.py`, `vcs/`, `code/index.py`).
- **No inventar métricas.** Cualquier número de rendimiento debe venir de un
  comando ejecutado y quedar en `docs/PERFORMANCE_BASELINE.md` con su comando.
- **No declarar terminado** algo sin prueba que lo ejerza (ver "definición de
  hecho" en `docs/IMPLEMENTATION_PLAN.md`).

## Entorno

- Python 3.14.6 en `.venv`. Ejecutar siempre con `.venv/bin/python`.
- macOS: **no existe `timeout`**; usar `gtimeout` o ejecutar sin límite.
- Ollama en `http://localhost:11434` con `llama3.1`, `qwen2.5-coder:7b`,
  `nomic-embed-text`, `qwen3:14b`.
- Rutas con espacios o IPs crudas (`127.0.0.1`) pueden ser bloqueadas por el
  guardián del entorno; preferir `localhost` y archivos temporales.

## Verificación obligatoria

```bash
cd <carpeta-del-proyecto>
.venv/bin/python -m pytest tests/test_novacode.py -q   # rápido, <1 s
.venv/bin/python -m pytest tests -q                    # completo, ~73 s
```

Ambas deben quedar en verde antes de dar una tarea por cerrada. La línea base es
58 y 416 pruebas pasando, respectivamente.

## Orden de trabajo acordado

1. Fase 0: medición (latencia, tokens, acierto del parser).
2. Fase 1 (P0): `config.py` → `permissions.py` → instrucciones completas →
   `compactacion.py`.
3. Fase 2: continuación, reintento por turno, `patch`, revert.
4. Fase 3: skills, subagentes, adjuntos, MCP, LSP — solo con uso real que lo
   justifique.

## Compatibilidad de CLI

Mantener `fluxcode` (y su alias `novacode`) con los flags actuales (`carpeta`, `-m/--model`, `-p/--print`,
`--auto`, `--resume`, `-c/--continue`) y los comandos con barra existentes. Cambiar
la interfaz rompe hábitos del usuario y los tests de `TestLanzador`.
