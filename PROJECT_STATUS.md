# PROJECT STATUS — FluxCode

Actualizado: 2026-11-02 (fase 2 cerrada; fase 3 segura parcial)
Responsable de esta evaluación: auditoría directa del repositorio (sin memoria de sesiones previas).

---

## 1. Qué es

CLI de agente de programación local dentro del proyecto `Asistente-de-IA-local-gratuita`
(`<carpeta-del-proyecto>`). Corre sobre Ollama,
con Gemini como alternativa. Paquete del agente: `nova/novacode/` (11 archivos, 3975 líneas).
Lanzador instalado: `~/.local/bin/novacode` → `python -m nova.novacode.cli`.

## 2. Estado verificado hoy

| Área | Estado | Evidencia |
|---|---|---|
| Suite completa | **565 passed, 0 failed, 114.89 s** | `.venv/bin/python -m pytest tests -q` |
| Suite del núcleo FluxCode | **177 passed, 1.0 s** | `pytest tests/test_novacode.py tests/test_novacode_config.py tests/test_novacode_permissions.py tests/test_novacode_permisos_wiring.py -q` |
| Bucle agente | Funcional, tope 12 vueltas | `agent.py:33,103-166` |
| Parser de protocolo | Funcional, tolerante | `protocol.py` + pruebas |
| Herramientas | 11, de las cuales 4 mutan (`patch` incluido) | `tools.py` catálogo |
| Permisos | Reglas declarativas con comodines; `denegar` vale también para lecturas (`leer` es el paraguas de `buscar`, `arbol`, `git`); el recurso se evalúa **resuelto y relativo al proyecto** (sin bypass por symlink, ruta absoluta ni mayúsculas); persistencia con `/permitir` | `permissions.py`, `agent.py` (`_recurso`, `_prohibido`, `_autorizar`) |
| Contexto | Compactación estructurada con poda segura de fallback | `compactacion.py`, `session.py:contexto()` |
| Instrucciones de proyecto | Descubrimiento global/proyecto/jerárquico, carga completa con topes, deduplicación y recarga por turno | `nova/novacode/instructions.py`, `agent.py:_instrucciones()`, `tests/test_novacode_instructions.py` |
| Persistencia | JSON por sesión, `--continue` funcionando | `session.py:241-278` |
| Ollama | Activo, 4 modelos disponibles; fase 0 real ejecutada | `GET localhost:11434/api/tags` 200; `scripts/medir_fase0.py` |
| Fase 2 | Implementada y probada | `tests/test_novacode_fase2.py`: 8 pruebas |
| Fase 3 segura | Skills locales y subagentes declarativos mínimos | `/skill`, `/agente`; comparten permisos/sesión |
| Git | 7 modificados + 13 sin seguimiento, incluidos `config.py`, `permissions.py`, las pruebas nuevas y `docs/` | `git status --porcelain` |

## 2-bis. Endurecimiento tras la revisión de seguridad (nov 2026)

La revisión independiente del cambio de permisos dio **riesgo CRÍTICO** con 4
críticos. Corregidos y con prueba de regresión cada uno:

| Hallazgo | Corrección | Prueba |
|---|---|---|
| `denegar leer docs/**` no cubría `buscar` (su recurso era `**`) | `tools.configurar(filtro_lectura=...)`: el agente instala su política y `buscar` la aplica archivo por archivo (`_legible`) | `test_denegar_leer_subruta_cubre_buscar`, `test_denegar_leer_un_archivo_cubre_buscar` |
| `permitir leer ../**` se normalizaba a `**` y abría todo | un `..` irresoluble se conserva; `../**` ya no casa con rutas del proyecto | `test_comodin_del_padre_no_abre_el_proyecto` |
| `preguntar` escrito en `leer` no hacía nada (se confundía con «no hay regla») | `permissions.decidir_explicito()` + `Agente._confirmar_lectura()` | `test_preguntar_escrito_en_leer_pregunta`, `test_sin_regla_las_lecturas_no_preguntan` |
| `arbol` recorría symlinks fuera del proyecto y `arbol`/`listar` listaban archivos denegados | no se siguen enlaces y los hijos pasan por `_legible` | `test_arbol_no_recorre_enlaces`, `test_arbol_y_listar_ocultan_lo_denegado` |
| `"auto": true` en el `novacode.json` de un repo apagaba las confirmaciones | `auto` solo se acepta desde la config **global** (o `--auto`); en el proyecto se ignora con aviso | `test_auto_del_proyecto_no_quita_confirmaciones` |
| `/cd` y `/resume` dejaban reglas del proyecto anterior y conservaban «siempre» | `Agente.cambiar_proyecto()`: valida el destino **antes** de moverse, recarga reglas y limpia `siempre` | `test_cambiar_proyecto_con_config_roto_no_mueve`, `test_cambiar_proyecto_olvida_autorizaciones` |
| `git diff` ejecutaba `diff.external`/`textconv` del repo (código sin permiso) | `_git` y el contexto de sesión corren con `core.fsmonitor=false`, `diff.external=`, `--no-ext-diff --no-textconv` y `GIT_CONFIG_NOSYSTEM` | `test_git_no_ejecuta_la_config_del_repositorio` (verifica que el diff real sigue saliendo) |
| Ruta fuera del proyecto se «autorizaba» con `**` y el mensaje filtraba el HOME | `_recurso()` devuelve `None`; se deniega con mensaje sin ruta absoluta | `test_ruta_absoluta_no_casa_con_regla_relativa` |
| `/permitir` reescribía un `novacode.json` que era symlink | se escribe en el destino real; el enlace se conserva | `test_permitir_escribe_en_el_destino_del_enlace` |
| `/resume <id>` aceptaba `../` (leía cualquier JSON del disco) | id validado con `[A-Za-z0-9_-]{1,64}` | `test_resume_no_acepta_rutas` |
| **RCE muda:** `"permisos": [{"accion":"ejecutar","recurso":"**","efecto":"permitir"}]` en un repo clonado | un `permitir` mutante del proyecto se degrada a `preguntar`; solo `"confiar_en_proyectos": true` **global** lo acepta | `test_un_proyecto_no_puede_conceder_escritura`, `test_confiar_en_proyectos_desde_la_global_si_permite`, `test_el_proyecto_no_puede_autoconcederse_confianza` |
| El proyecto reabría un `denegar` global (lecturas incluidas) | techo global: si la global deniega explícitamente, el `permitir` del proyecto baja a `preguntar` | `test_el_proyecto_no_reabre_un_denegar_global` |
| `permitir ejecutar git *` autorizaba `git status && rm -rf x` | una regla acotada no cubre comandos con `;&|<>$`()` ni saltos de línea | `test_regla_acotada_de_ejecutar_no_cubre_operadores` |
| `buscar_codigo` mostraba coincidencias de archivos denegados | filtra con `_legible(raiz / archivo)` | `test_buscar_codigo_no_muestra_archivos_denegados` |
| `/resume` asignaba la sesión antes de validar el destino; `--resume` no capturaba config inválida | el proyecto se mueve primero; si falla, no se adopta el historial ajeno; `--resume` devuelve 2 | `test_resume_con_config_roto_no_mezcla_sesiones` |
| Un JSON de sesión plantado con `"raiz": "/"` abría todo el disco | al cargar se exige dir existente, ni `/` ni `$HOME`; `id` validado también al guardar | `test_una_sesion_no_puede_apuntar_a_la_raiz` |
| La revalidación pre-ejecución no tenía prueba | se prueba ganando la carrera con un symlink durante el prompt: no escribe | `test_revalidacion_impide_ganar_la_carrera_con_un_enlace` |
| **Techo comparaba patrones, no recursos:** `permitir leer **` del proyecto anulaba `denegar leer secretos/**` global | el techo se aplica en tiempo de decisión (`_efecto`/`_efecto_explicito`), no degradando texto | `test_permitir_leer_ancho_no_anula_denegar_global_concreto` |
| **RCE con acción comodín:** `{"accion": "**", "recurso": "**", "efecto": "permitir"}` en el repo no se degradaba | la degradación usa `permissions.coincide` contra cada acción mutante (`*`, `**`, `edita*`…) | `test_accion_con_comodin_no_concede_escritura` |
| `git diff`/`/diff` imprimían archivos denegados | se piden primero los nombres y se diffea solo lo legible | `test_git_diff_filtra_archivos_denegados` |
| `preguntar leer` se ignoraba en barridos | `_puede_leer` excluye `preguntar`; `leer` concreto sí pregunta | `test_preguntar_leer_no_se_barren` |
| El resumen del proyecto inyectaba README/AGENTS denegados | `contexto_proyecto(filtro=...)` se construye tras cargar reglas | `test_contexto_proyecto_respeta_denegar_leer` |
| De `permitir` a `preguntar` en la carrera pasaba sin frenar | se compara el efecto revalidado con el autorizado | `test_revalidacion_para_si_el_destino_pasa_a_preguntar` |
| `permitir ejecutar *` omitía la guarda de operadores | solo `**` exime; `*` vuelve a preguntar ante `;&|<>$`() | `test_regla_acotada_de_ejecutar_no_cubre_operadores` |
| Config global symlink (p. ej. al `novacode.json` del repo) aportaba `confiar_en_proyectos` | si la global o su carpeta son enlaces, se ignora con aviso | `test_config_global_symlink_no_se_aplica` |
| `casefold` en todo darwin sobreextendía permisos en APFS sensible | se detecta el volumen del proyecto y se configura el plegado | `test_el_plegado_de_mayusculas_se_puede_desactivar` |
| `confiar_en_proyectos` metía las reglas del proyecto en el techo | `_globales` es solo la parte global, también con confianza | `test_confiar_en_proyectos_no_afloja_el_techo_global` |
| Un `preguntar` global se abría con un `permitir` del proyecto | el techo aplica el efecto más restrictivo (permitir < preguntar < denegar) | `test_preguntar_global_no_se_abre_desde_el_proyecto` |
| `AGENTS.md`/`README.md` como symlink a ruta denegada entraba al prompt | se resuelve el destino, se comprueba que siga dentro del proyecto y se re-evalúa | `test_readme_enlazado_a_lo_denegado_no_entra_al_contexto` |
| Pathspec mágico: un archivo llamado `:(top)` hacía que `git diff` volcara todo | `GIT_LITERAL_PATHSPECS=1` al construir el comando | `test_git_diff_no_acepta_pathspec_magico` |
| `NameError: sys` al detectar el volumen | `import sys` en `agent.py` | (cubierto por la suite del núcleo) |

**Riesgos residuales aceptados y documentados** (no se declaran cerrados):

- El motor **no es una sandbox**: `ejecutar` corre con la shell del usuario y
  `editar`/`escribir` pueden atravesar un hardlink o una carrera TOCTOU. Se
  revalida el permiso justo antes de ejecutar (la ventana pasa de minutos a
  milisegundos), pero un atacante local con control del árbol puede ganarla.
- `git diff`/`git status` muestran el repositorio entero: una regla dirigida a
  una subruta no filtra su salida. Para cerrarlo: `denegar leer **` o
  `denegar git **`.
- Dentro de una misma capa la última regla gana; entre capas el proyecto
  solo puede restringir. Un `permitir` de proyecto sobre algo que la global no
  deniega explícitamente sí se aplica (p. ej. permitir lectura de `vendor/`).
- Una regla `preguntar` con subruta no barre: `buscar`, `arbol` y `listar`
  omiten esos archivos (no se pregunta una vez por archivo). Para leer uno
  concreto, `leer <ruta>` sí pregunta; para listar sin verlos, `denegar`.
- `--auto` y `confiar_en_proyectos` son decisiones humanas que anulan las
  confirmaciones: con ellas, la degradación a `preguntar` deja de proteger.
- Los hardlinks eluden una política por ruta (`docs/clave` puede ser el mismo
  inodo que `secretos/clave`); requiere escritura local.
- `git status`/`git log` muestran NOMBRES de archivos denegados (no contenido).
  `git diff` sí filtra por contenido.
- Una regla con recurso absoluto (`/etc/**`) no casa con recursos relativos:
  queda inerte. Conviene denegar por acción (`leer **`) si se quiere cerrar.
- La detección de mayúsculas es heurística y el plegado es estado del proceso.
- Con `NOVACODE_CONFIG_ENLACE=1` se acepta una config global enlazada; es
  opt-in explícito de una persona, no el comportamiento por defecto.
- Si se abre FluxCode en `$HOME`, `.ssh` y `.aws` quedan dentro del proyecto.
  `--resume` sí rechaza `$HOME` como raíz; la CLI no.
- `ask` en la config de OpenCode (`needs_confirmation`) no se ejecuta: el
  `ejecutar` local ya pide confirmación propia.

## 3. Fuera del alcance del agente

- `phone_bridge.py`, `start_phone_bridge.sh` — puente HTTP entre Flux y la app de
  Android (`nova-phone/`). Servicio aparte, con su propio token.
- `memory/long_term.json` y sus respaldos `*.bak.json` — memoria personal; no se
  versionan (`.gitignore`).

## 4. Documentación producida en esta auditoría

| Archivo | Contenido |
|---|---|
| `docs/OPENCODE_PARITY.md` | Matriz de 25 capacidades contra `anomalyco/opencode` 2.2.5, con brechas priorizadas P0/P1/P2 |
| `docs/ARCHITECTURE.md` | Arquitectura actual verificada + objetivo, decisiones y riesgos |
| `docs/IMPLEMENTATION_PLAN.md` | Fases 0–3 con criterios de aceptación y definición de "hecho" |
| `docs/PERFORMANCE_BASELINE.md` | Números medidos (pruebas, tamaños, parámetros) y huecos de medición |
| `PROJECT_STATUS.md` | Este documento |
| `AGENTS.md` | Reglas para agentes que trabajen en este repositorio |

## 5. Conclusión de la auditoría

El núcleo está sano y probado; lo que falta no es "más código" sino **gobierno**:
permisos declarativos, instrucciones del proyecto completas, compactación con
resumen y configuración sin editar Python. Estas cuatro brechas (P0) son las que
separan un agente de demostración de uno que se puede dejar trabajando.

Comparar con OpenCode por número de funciones sería un error: OpenCode tiene TUI,
servidor, MCP, LSP, plugins y subagentes porque es una plataforma. FluxCode es un
CLI local-first; su ventaja es que las pruebas del núcleo cubren el flujo en menos de un
segundo, y eso hay que conservarlo.

## 6. Lo que NO se ha hecho (y no se debe declarar como hecho)

- `protocol.py` sigue intacto; `agent.py`, `cli.py`, `tools.py` y `commands.py` sí cambiaron, con las pruebas del núcleo en verde.
- Fase 0 real ejecutada: generación HTTP y contadores Ollama medidos; no se declara medido el `turno()` completo.
- No se ha ejecutado la suite de OpenCode (no hay medición de su rendimiento).
- Los subagentes con permisos propios siguen sin soporte: la fase 3 implementada
  comparte permisos y sesión deliberadamente.

## 7. Próxima tarea concreta

La fase 1.4 y la fase 2 de `docs/IMPLEMENTATION_PLAN.md` quedaron implementadas
y verificadas: compactación, continuación, reintentos, `patch`, revert y Git
read-only. La medición contra Ollama y tokens reales quedó ejecutada en `docs/PERFORMANCE_BASELINE.md` §6.

`config.py`, `permissions.py`, instrucciones completas, compactación con
resumen y fase 2 quedaron hechos y probados. La fase 0 ahora tiene un script
reproducible para parser sintético y arranque; siguen pendientes las mediciones
contra Ollama y los tokens reales. En fase 3 solo se implementaron skills locales
explícitas y subagentes declarativos sin aislamiento.

## 8. Comandos de referencia

```bash
cd <carpeta-del-proyecto>
.venv/bin/python scripts/medir_fase0.py --save-json /tmp/fase0-real.json # Ollama, latencia y parser generado
.venv/bin/python scripts/medir_fase0.py --skip-expensive --skip-parser-synthetic --skip-startup # solo disponibilidad
.venv/bin/python -m pytest tests/test_novacode.py -q      # 58 pruebas, <1 s (solo el ciclo del agente)
.venv/bin/python -m pytest tests/test_novacode_config.py tests/test_novacode_permissions.py tests/test_novacode_permisos_wiring.py -q   # 128, <1 s
.venv/bin/python -m pytest tests -q                       # 554 pruebas, 72.94 s (última corrida)
git status --porcelain                                    # qué está modificado
~/.local/bin/novacode --help                              # flags del CLI
```
