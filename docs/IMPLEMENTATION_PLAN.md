# Plan de implementación — paridad funcional con OpenCode

Base: `docs/OPENCODE_PARITY.md` (brechas) y `docs/ARCHITECTURE.md` (diseño objetivo).
Regla del plan: **cada fase termina con pruebas en verde y una medición**, no con
una promesa. La suite completa (`535 passed`) debe seguir pasando al final de cada
fase.

Orden: primero lo que hace confiable al agente (P0), después lo que da control
(P1), y al final lo que diferencia (P2).

---

## Fase 0 — Medir antes de tocar (½ día)

Sin esto no se puede demostrar que una mejora mejora.

| Tarea | Entregable | Criterio de aceptación |
|---|---|---|
| 0.1 Medir latencia de generación con `qwen2.5-coder:7b` y `qwen3:14b` en una tarea fija de FluxCode | Tabla en `docs/PERFORMANCE_BASELINE.md` §6 | **Hecho**: 3 repeticiones por modelo, mediana, peor caso y contadores Ollama |
| 0.2 Registrar `prompt_eval_count`/`eval_count` de la API | Sección §6 del mismo documento | **Hecho**: valores reales por repetición; no se declara medido el `turno()` completo |
| 0.3 Medir tasa de acierto del parser con modelos generativos locales | `scripts/medir_fase0.py` + resultado | **Hecho**: 20 respuestas por modelo; `nomic-embed-text` no aplicable |
| 0.4 Medir arranque del CLI | Fila en la tabla | **Hecho**: `python -m nova.novacode.cli --help` × 3 |

**Resultado:** la generación de `qwen3:14b` fue más lenta que la de
`qwen2.5-coder:7b` en la tarea fija. La medición no cubre `turno()` completo.

## Fase 1 — Los cuatro P0 (5–7 días)

### 1.1 `nova/novacode/config.py` — configuración declarativa  ·  HECHO

Estado: implementado y probado (`config.py`, 28 pruebas). Desviaciones
conscientes: `agents` todavía se trata como clave desconocida (avisa, no falla)
y la capa CLI cubre solo `--model` y `--auto`.

- Archivo `novacode.json` en la raíz del proyecto,
  más `~/.config/novacode/config.json` global. Merge por capas: global → proyecto
  → flags de CLI.
- Claves mínimas: `model`, `permissions`, `instructions`, `compaction {auto, keep}`,
  `tool_output.max_chars`, `auto`, `agents`, `commands`.
- Validación al arrancar: clave desconocida = aviso; valor inválido = error claro.

**Aceptación:** `tests/test_novacode_config.py` con casos de merge, clave
desconocida, JSON roto y ausencia de archivo (defaults). El CLI arranca igual sin
archivo de config.

### 1.2 `nova/novacode/permissions.py` — reglas de permiso  ·  HECHO

Estado: implementado y probado (`permissions.py` + `test_novacode_permissions.py`
+ `test_novacode_permisos_wiring.py`). Desviaciones conscientes: «siempre» sigue
siendo solo de sesión y la persistencia se hace con `/permitir`. Escribir un
archivo del usuario como efecto secundario de un «a» pulsado a la ligera era
peor que pedirlo explícito. Las reglas que **autorizan** escribir o ejecutar se
guardan en la config global (`~/.config/novacode/config.json`); las que
restringen, en el `novacode.json` del proyecto. Motivo: el archivo del proyecto
lo puede traer un repo clonado, y entonces concedería ejecución sin que nadie
lo pidiera. Los `permitir` mutantes que vengan del proyecto se degradan a
`preguntar` salvo `"confiar_en_proyectos": true` en la config global.

- `Regla(accion, recurso, efecto)` con `efecto ∈ {permitir, denegar, preguntar}`.
- Evaluación de la última a la primera; comodines `*` y `**` sobre acción y ruta.
- Respuesta del usuario ampliada: `sí` / `siempre` / `no` (equivalente a
  `once|always|reject`). «Siempre» vale lo que queda de sesión; la persistencia
  es un paso aparte y explícito: `/permitir <herramienta> <recurso> [efecto]`
  escribe la regla al final del `novacode.json` del proyecto.
- `agent.py` deja de decidir: consulta `permissions.decidir(herramienta, args)`
  con el recurso **resuelto** (`Proyecto.resolver` + `Proyecto.rel`), no con el
  texto del modelo: sin eso, `docs/nova/x.py` (con `docs/nova` symlink) y una
  ruta absoluta dentro del proyecto escrituraban fuera de la regla.
- Efecto por defecto si no hay reglas: **el comportamiento actual** (preguntar
  todo lo que muta), para no cambiar la experiencia sin que el usuario lo pida.

**Aceptación:** `tests/test_novacode_permissions.py` — orden de evaluación,
comodines, `decidir()` de última a primera (una `permitir` posterior abre una
`denegar` anterior) y `recurso_de()` colapsando `..`; `/permitir` con su prueba
de escritura y de aplicación en caliente; y que `denegar` valga también para
herramientas que no mutan.
Prueba de integración: con `permisos: [{accion:"editar", recurso:"docs/**",
effect:"allow"}]`, editar en `docs/` no pregunta y editar en `nova/` sí.

### 1.3 Instrucciones completas (`session.py` + `instructions.py`)

- Descubrir `AGENTS.md` y `CLAUDE.md` en: global (`~/.config/novacode/`), raíz del
  proyecto, y subdirectorios hasta profundidad 2; más las rutas de
  `config.instructions`.
- Cargar el archivo **completo** hasta un tope configurable (por defecto 20 000
  caracteres por archivo). Si se recorta: aviso visible en `render`, nunca
  silencioso.
- Orden estable y deduplicado por ruta.

**Aceptación:** prueba con un `AGENTS.md` de 300 líneas que verifica que llega
entero al system prompt; prueba de recarga al cambiar el archivo entre turnos;
prueba de que un `AGENTS.md` en subdirectorio no se duplica con el de la raíz.

### 1.4 `nova/novacode/compactacion.py` — resumen estructurado · HECHO

- Disparador: cuando el coste estimado supera `presupuesto * 0.85`.
- Resumen con la misma plantilla que OpenCode: `Objective / Requirements /
  Decisions / Work State (Completed, Active, Blocked) / Next Move / Relevant Files
  / Important Context`.
- Se conservan **literalmente** los últimos N turnos (`keep`, por defecto 4) y el
  primer mensaje del usuario.
- El resumen se inserta como turno `system`/`resumen` y **no** borra los turnos
  originales del JSON: se marca el punto de corte, para poder volver atrás.
- Fallback: si el resumen no trae las secciones esperadas tras un reintento, se
  aplica la poda actual y se avisa. Nunca se pierde la sesión.
- Comando `/compactar` para forzarlo.

**Aceptación:** `tests/test_novacode_compactacion.py` — disparo por umbral,
plantilla respetada con modelo guionado, conservación de la cola literal,
supervivencia del requisito inicial tras 3 compactaciones encadenadas, y fallback
cuando el modelo responde basura.

**Evidencia ejecutada:** `.venv/bin/python -m pytest
tests/test_novacode_compactacion.py -q` → `6 passed`; `.venv/bin/python -m
pytest tests -q` → `546 passed, 13 warnings, 67.83s`.

**Cierre de fase 1:** los cuatro módulos con pruebas y suite completa en verde.
La medición de tokens por vuelta de la fase 0 sigue pendiente y no se inventa.

## Fase 2 — Control y confianza (4–5 días) · IMPLEMENTADA

| Tarea | Detalle | Aceptación |
|---|---|---|
| 2.1 Continuación tras 12 vueltas | Ofrece «sigo» en modo interactivo; `--print`/`--auto` continúa hasta `limite_vueltas` (48 por defecto) | `tests/test_novacode_fase2.py::test_print_continua_hasta_el_tope_duro` |
| 2.2 Reintento por turno | Clasifica red/contexto/herramienta/salida inválida; reintenta red y contexto con tope configurable | `::test_reintenta_fallo_de_red_por_turno` |
| 2.3 Herramienta `patch` | Unified diff multi-hunk, verificación completa antes de reemplazo atómico y diff resultante | `::test_patch_multi_hunk_es_atomico` |
| 2.4 Revert de ediciones | Snapshot binario previo, persistible en la sesión, y `/revertir` | `::test_revertir_restaura_bytes_previos` |
| 2.5 `git` con más acciones | `log`, `show`, `blame` read-only y salida limitada a 50 000 caracteres | `::test_git_log_show_blame_son_solo_lectura` |

Evidencia ejecutada: `.venv/bin/python -m pytest tests/test_novacode_fase2.py -q` →
`8 passed`; las pruebas focalizadas del núcleo y fase 2 → `196 passed`.

## Fase 3 — Diferenciación (capacidades seguras implementadas)

Solo se acomete si hay uso real que lo justifique. Orden por valor/coste:

1. **Skills** (`skills/<nombre>/SKILL.md`): implementado con `/skill <nombre>`;
   solo las activadas se cargan en el prompt del siguiente turno.
2. **Subagentes declarativos mínimos**: implementados mediante `agents`/`agentes`
   en JSON y `/agente <nombre>`. Reutilizan el agente y comparten sesión y
   permisos; no son un aislamiento de seguridad.
3. **Adjuntos** (imágenes/PDF): pendiente; no hay infraestructura trivial segura.
4. **MCP**: coste alto; solo si aparece un servidor concreto que se vaya a usar.
5. **LSP**: coste alto; posponer hasta que haya edición multi-archivo real.
6. **Websearch/webfetch**: contradice el objetivo local-first por defecto; si se
   añade, desactivado y explícito.

## Riesgos del plan

| Riesgo | Mitigación |
|---|---|
| La compactación con modelos de 7B produce resúmenes pobres | Plantilla estricta + reintento + fallback a poda; medir en fase 0 |
| Cambiar `agent.py` rompe las pruebas del núcleo | Ejecutar `tests/test_novacode.py` en cada paso; no tocar `protocol.py` (verificado tras 1.1 y 1.2) |
| Reglas de permiso mal escritas dejan pasar escrituras | Validación de la regla antes de escribirla + `normpath` en el recurso (una regla `docs/**` no abre `docs/../nova/`) + `denegar` sobre toda herramienta + prueba de regresión por cada hueco encontrado |
| Alcance creep hacia OpenCode completo | Cada fase 3 requiere justificación de uso real, no de paridad |
| Confundir "código escrito" con "capacidad verificada" | Ninguna tarea se marca hecha sin su prueba y su comando reproducible |

## Definición de "hecho" (aplica a toda tarea)

1. Existe el código y está enlazado desde el flujo real (no módulo huérfano).
2. Existe al menos una prueba que falla si se quita la funcionalidad.
3. `pytest tests -q` sigue en verde.
4. `docs/OPENCODE_PARITY.md` actualiza el estado de la fila correspondiente.
5. El comando para reproducir la verificación está escrito en el commit o en el doc.
