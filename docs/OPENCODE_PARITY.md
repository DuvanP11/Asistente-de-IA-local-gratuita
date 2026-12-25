# Matriz de paridad: FluxCode vs. OpenCode

Referencia auditada: `anomalyco/opencode`, rama `dev`, versión 2.2.5, licencia MIT
(clon de solo lectura en `/var/folders/vy/5v_v62m16j33rjpr_k0z818h0000gn/T/opencode/opencode-ref`).

Objeto de estudio: `nova/novacode/` (3975 líneas, 11 archivos) dentro de
`<carpeta-del-proyecto>`.

Regla de este documento: **"Implementado" exige código localizado y prueba que lo
ejerza.** Si solo existe el código pero ninguna prueba lo cubre, se marca "Parcial"
y se dice por qué.

Escalas: estado `Implementado` / `Parcial` / `Ausente`; prioridad `P0` (bloquea
uso real), `P1` (calidad y confianza), `P2` (diferenciación, puede esperar).

---

## 1. Resumen ejecutivo

FluxCode ya resuelve el núcleo que hace útil a un agente de terminal: bucle
multi-paso, llamadas a herramientas con parser tolerante, reglas de permiso
declarativas, configuración por JSON, lectura de proyecto, poda de contexto y
persistencia de sesión. La fase 2 añade continuación con tope duro, `patch`,
revert, reintentos clasificados y Git read-only ampliado.

Lo que **no** tiene, comparado con OpenCode, se concentra en tres bloques:

1. **Gobierno de permisos (resto)**: hay reglas `acción/recurso/efecto` con
   comodines y se guardan con `/permitir`, pero no hay permisos por agente, ni
   `Unattended`, ni la respuesta `once|always|reject` integrada en la interfaz
   (hoy es `s/n/a` más `x` para EOF).
2. **Contexto largo**: FluxCode recorta; OpenCode resume con plantilla
   estructurada, conserva una cola literal y puede precomputar el resumen.
3. **Instrucciones ambientales**: FluxCode descubre `AGENTS.md`/`CLAUDE.md`
   globales, de proyecto y jerárquicos, los carga completos hasta un tope y los
   recarga entre turnos; OpenCode además admite fuentes remotas.
4. **Extensiones**: agentes/subagentes, skills, MCP, LSP y websearch no existen en
   FluxCode.

La ventaja de FluxCode es la estabilidad: 177 pruebas del núcleo en menos de
un segundo, con modelo sustituido por guion fijo. Cualquier paridad debe
conservar eso.

## 2. Matriz

| # | Capacidad | OpenCode (fuente real) | FluxCode (fuente real) | Estado | Brecha concreta | Prioridad |
|---|---|---|---|---|---|---|
| 1 | Bucle agente multi-paso | `packages/core/src/session/runner/step.ts` (319 l.), `llm.ts` (457 l.); continuación automática vía `Outcome.Completed{needsContinuation}` | `nova/novacode/agent.py` `turno()` con bloques de 12 y `limite_vueltas` configurable | Implementado (local) | En interactivo ofrece «sigo»; `--print`/`--auto` continúa hasta el tope duro | P1 |
| 2 | Límite de pasos con mensaje de cierre | `session/runner/max-steps.ts`: `MAX_STEPS_PROMPT` prohíbe herramientas y exige resumen del trabajo hecho/pendiente | `agent.py` mensaje de texto al agotar vueltas | Parcial | OpenCode desactiva herramientas explícitamente; FluxCode solo avisa | P2 |
| 3 | Protocolo de herramientas | Tool calls nativas del proveedor, normalizadas en `packages/ai` | `nova/novacode/protocol.py`: texto `<tool>{...}</tool>` + tool calls nativas, parser indulgente (acepta `arguments`, args en la raíz, cercas markdown) | Implementado | Cubierto por pruebas; funcionalmente equivalente para modelos locales | — |
| 4 | Catálogo de herramientas | 18 en `packages/core/src/tool/plugin/`: `artifact, edit, file-diff, glob, grep, image-generate, mcp-resource, opencode, patch, question, read, schedule, shell, skill, subagent, todo, webfetch, websearch, write` | `nova/novacode/tools.py` añade `patch`; `/skill` y `/agente` son comandos deterministas | Parcial | Faltan `todo`, `question`, web, adjuntos y servidores externos | P1 |
| 5 | Herramientas que mutan | Marca por herramienta + reglas de permiso | Bandera `muta=True` en `editar`, `escribir`, `ejecutar` (`tools.py:499,522,568`) | Implementado | El mecanismo existe y desde la fase 1.2 la política también (fila 6) | — |
| 6 | Motor de permisos por reglas | `packages/core/src/permission.ts`: `evaluate()` recorre los rulesets y usa `findLast` + `Wildcard.match` sobre `action`/`resource`; efecto `allow|deny|ask`; respuesta `once|always|reject` (`packages/schema/src/permission.ts`); `Unattended` para trabajo sin humano; `permission/saved.ts` persiste lo concedido | `nova/novacode/permissions.py` (`decidir()` última-gana, comodines `*`/`**`, `recurso_de()` con `normpath`) + `agent.py` `_autorizar()`/`_prohibido()` + `/permitir` (escribe la regla en `novacode.json`) | Implementado (parcial) | Funciona lo que importa: `editar docs/**` sin preguntar, `deny` que vale también para `leer`, y prohibiciones globales que sobreviven a la config del proyecto (las listas se suman). Falta: permisos por agente, `Unattended`, y persistir desde el «siempre» del prompt (hoy exige `/permitir` explícito) | **P0** |
| 7 | Agentes y subagentes | `packages/core/src/agent.ts`; `packages/schema/src/agent.ts` (`mode: subagent\|primary\|all`, `steps`, `permissions`, `model`, `system`); `tool/plugin/subagent.ts` | `config.agentes` + `/agente`, reutiliza `agent.py` | Parcial | Es declarativo y comparte sesión/permisos; no ofrece aislamiento ni delegación paralela | P2 |
| 8 | Skills | `packages/core/src/skill.ts` (fuentes Directory/Url/Embedded) + `skill/discovery.ts` + `skill/instructions.ts`; mención desde el prompt en `session/prompt.ts` | `skills/<nombre>/SKILL.md` + `/skill <nombre>` | Parcial | Solo carga local y explícita; no URLs ni catálogo remoto | P2 |
| 9 | Instrucciones ambientales (`AGENTS.md`) | `packages/core/src/instruction-discovery.ts`: descubre global + proyecto, orden de render configurable, `add/update/remove`, recarga al cambiar; `config.instructions` acepta rutas y URLs | `nova/novacode/instructions.py` + `agent.py:_instrucciones()`: descubre global/proyecto/subdirectorios hasta profundidad 2, deduplica, carga hasta 20 000 caracteres por archivo y recarga cada turno; URLs remotas se rechazan local-first | Implementado (parcial) | Falta soporte remoto y operaciones dinámicas equivalentes a `add/update/remove`; el tope total es 24 000 caracteres | **P0** |
| 10 | Compactación de contexto | `packages/core/src/session/compaction.ts` (1246 l.): `auto`, `buffer` (15 % con mínimo 16 000 tokens), `keep` (cola literal), `precompute` a 0.85 del techo; plantilla de resumen con secciones `Objective / Requirements / Decisions / Work State / Next Move / Relevant Files / Important Context`; niveles de recorte del transcript (`OUTPUTS_CLIPPED`, `OUTPUTS_REMOVED`, `USER_ONLY`, `OMITTED`) | `nova/novacode/compactacion.py` + `session.py`: dispara sobre `presupuesto * 0.85`, valida plantilla, reintenta una vez, conserva primer mensaje y cola literal, y guarda resumen/corte junto con todos los originales | Implementado (local) | No replica los niveles internos de OpenCode, pero la sesión puede recuperar el contexto compacto y retroceder al JSON original | **P0** |
| 11 | Persistencia de sesión | SQLite (`packages/core/src/database`) + `session/store.ts` (269 l.) + `session/history.ts` | JSON por sesión en `_carpeta_sesiones()` (`session.py:241-278`); `ultima_sesion()`, `sesiones_recientes()` | Implementado | Formato distinto, misma función; sin índice ni consultas | — |
| 12 | Reintentos | `session/runner/retry.ts` + `model-retry.ts`: política por error, backoff, hook de plugin, solo errores reintentables | `agent.py:_pensar_con_reintento`: clasifica red/contexto/herramienta/salida y limita reintentos | Implementado (local) | Las herramientas no se reejecutan automáticamente; se informa su error al modelo | P1 |
| 13 | Errores tipados y recuperación | `SessionError` (schema), `DeclinedError`, `CorrectedError`, `BlockedError`, `NotFoundError`; `Outcome.Retry/Continue/RecoverFull/Compacted/OutputLimit` | Excepciones Python + mensajes; `PermisoDenegado` en `tools.py`; `_rescatar()` en `agent.py` para nombres casi correctos | Parcial | No hay taxonomía que permita decidir entre reintentar, compactar o abortar | P1 |
| 14 | Configuración declarativa | `opencode.json/jsonc` con `packages/schema/src/config.ts`: `model`, `default_agent`, `permissions`, `policies`, `agents`, `commands`, `skills`, `instructions`, `mcp`, `lsp`, `formatter`, `compaction`, `tool_output`, `providers`…; `config/discovery.ts`, `watch.ts` | `nova/novacode/config.py`: merge global/proyecto de `skills`, `agents`, `limite_vueltas` y `reintentos_turno` además de lo anterior | Implementado (parcial) | Comandos definidos por usuario, MCP, LSP y web siguen fuera de alcance | **P0** |
| 15 | Comandos con barra | Definidos en config (`commands`) y ejecutados por la TUI | `nova/novacode/commands.py`: `help, salir/exit/quit, clear/nuevo, model/modelo, files/archivos, diff, status/estado, cd, index/indexar, context/contexto, tools/herramientas, auto, resume/sesiones, save/guardar` | Implementado (local) | Equivalente funcional, distinto conjunto; sin comandos definidos por el usuario | P2 |
| 16 | Truncado de salida de herramientas | `packages/core/src/tool-output.ts` + `tool_output` configurable | `tools.py:50-52` recorta a `MAX_SALIDA = 12 000` caracteres con aviso; `MAX_LINEAS_LEER = 900` | Implementado | `tool_output.max_chars` se configura en JSON; sigue siendo un tope global, no por herramienta | P2 |
| 17 | Adjuntos e imágenes | `session/prompt.ts` `materializeAttachment` (redimensiona PNG/JPEG/GIF/WebP/BMP, tope de bytes, blobs persistentes) | No existe | Ausente | No se puede pasar un pantallazo o un PDF al agente | P2 |
| 18 | MCP | `config.mcp` + `tool/plugin/mcp-resource.ts` | No existe | Ausente | Sin servidores externos de herramientas | P2 |
| 19 | LSP y diagnósticos | `lsp.ts`, `lsp-event.ts` | No existe | Ausente | El agente no ve errores de tipos del editor | P2 |
| 20 | Snapshots y revert | `snapshot.ts`, `session/revert.ts` | `Estado.previos`, `Sesion` y `/revertir` restauran bytes previos | Implementado (local) | El snapshot es por sesión; no sustituye un control de versiones | P1 |
| 21 | Streaming a la interfaz | Bus de eventos + TUI (`packages/tui`, 257 archivos) | `nova/novacode/render.py` con Rich: streaming de texto, diffs, banner; `mascota.py` anima | Parcial | Sin eventos estructurados (no hay hooks de UI ni plugins) | P2 |
| 22 | Plugins y hooks | `packages/plugin` (95 archivos), `plugin/hooks.ts` (`session.prompt`, `session.retry`, …) | No existe | Ausente | Sin puntos de extensión | P2 |
| 23 | Websearch / webfetch | `tool/plugin/websearch.ts`, `webfetch.ts`, `config.websearch` | No existe | Ausente | El agente no consulta la web (decisión de diseño local-first, no un olvido) | P2 |
| 24 | Multi-proveedor | `provider.ts` (570 l.), catálogo models.dev, credenciales | Ollama (`ollama_client.py`) + Gemini opcional (`nova/brain/router.py`, `settings.llm_backend`) | Parcial | Dos backends frente a decenas; suficiente para local-first | — |
| 25 | Pruebas del núcleo y medición de fase 0 | Suites por paquete | 183 pruebas del núcleo; `scripts/medir_fase0.py` consulta `/api/tags`, mide generación HTTP y parser con 20 respuestas/modelo | Implementado | Medición real: `qwen2.5-coder:7b` 6028.354 ms de mediana, `qwen3:14b` 41845.903 ms; parser 100%, 100% y 0% para coder, qwen3 y llama3.1; embeddings no aplicable | — |

## 3. Brechas ordenadas por impacto

**P0 — sin esto el agente no es confiable en trabajo real**

1. **Reglas de permiso declarativas** (fila 6). Hoy solo hay sí/no interactivo.
   Sin reglas no se puede dejar al agente trabajar desatendido en un
   subdirectorio sin que pregunte por cada escritura.
2. **Instrucciones del proyecto completas** (fila 9). Recortar `AGENTS.md` a 700
   caracteres contradice la razón de tener el archivo.
3. **Compactación con resumen** (fila 10). La poda actual descarta requisitos y
   decisiones; es la causa más probable de que una sesión larga "olvide" lo
   acordado.
4. **Configuración declarativa** (fila 14). Mientras la política viva en Python,
   cada ajuste es un cambio de código.

**P1 — confianza y control**

5. Continuación tras el límite de vueltas (fila 1).
6. Reintento a nivel de turno con clasificación de errores (filas 12 y 13).
7. Herramienta `patch` para ediciones múltiples (fila 4).
8. Revert de ediciones (fila 20).

**P2 — diferenciación, no urgente**

9. Agentes/subagentes (fila 7), skills (fila 8), MCP (fila 18), LSP (fila 19),
   adjuntos (fila 17), plugins (fila 22), web (fila 23).

## 4. Lo que NO se debe copiar

- La arquitectura Effect/Context/Layer de TypeScript: reescribir FluxCode sobre
  ese modelo rompería 416 pruebas y no aporta nada a un agente Python local.
- El bus de eventos y el servidor: FluxCode es un CLI, no un servicio.
- El catálogo de 18 herramientas completo: solo tiene sentido con los
  subagentes y el LSP que las consumen.

Se copian **contratos y comportamiento**, no estructura interna: el orden de
evaluación de permisos, la forma del resumen de compactación, la discovery de
instrucciones y la semántica de `once/always/reject`.

## 5. Evidencia de esta auditoría

- Conteo de líneas propio: `wc -l` sobre `packages/core/src/{agent,tool,permission,provider,skill}.ts` y `session/*.ts`.
- `permission.ts` leído hasta el `layer` (evaluación, tipos de error, `Unattended`).
- `compaction.ts` leído: `Settings`, constantes de reserva y `SUMMARY_TEMPLATE` completo.
- `instruction-discovery.ts`, `packages/schema/src/{config,permission,agent}.ts` leídos.
- `session/runner/{step,llm,max-steps,retry}.ts` leídos (firma, `Outcome`, política de reintento).
- FluxCode: `tools.py`, `agent.py`, `session.py`, `commands.py`, `cli.py`, `protocol.py` inspeccionados con `grep -n` sobre definiciones, no de memoria.
