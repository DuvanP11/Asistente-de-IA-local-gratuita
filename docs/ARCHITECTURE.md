# Arquitectura de FluxCode

Estado: **actual + objetivo**, separados con claridad.
Fecha: 2026-10-31. Fuente: lectura del código en `nova/novacode/` (3975 líneas, 11 archivos).

---

## 1. Arquitectura actual (verificada)

```
                      ┌──────────────────────────────┐
      teclado ───────▶│ cli.py  (argparse + REPL)    │
                      │  carpeta -m/-p --auto        │
                      │  --resume -c                 │
                      └───────────┬──────────────────┘
                                  │
              ┌───────────────────┴────────────────────┐
              ▼                                        ▼
      ┌───────────────┐                       ┌──────────────────┐
      │ commands.py   │  /help /diff /model   │ agent.py         │
      │ 18 comandos   │  /context /auto ...   │ Agente.turno()   │
      └───────┬───────┘                       └────────┬─────────┘
              │                                        │
              │            ┌───────────────────────────┼──────────────────────────┐
              │            ▼                           ▼                          ▼
              │     ┌─────────────┐            ┌──────────────┐          ┌──────────────┐
              │     │ protocol.py │            │ session.py   │          │ tools.py     │
              │     │ system      │            │ Sesion       │          │ 10 herram.   │
              │     │ prompt +    │            │ turnos       │          │ catálogo     │
              │     │ parser      │            │ poda+guarda  │          │ cerrado      │
              │     └──────┬──────┘            └──────┬───────┘          └──────┬───────┘
              │            │                          │                         │
              │            └──────────────┬───────────┴─────────────────────────┘
              │                           ▼
              │                 ┌───────────────────┐
              │                 │ render.py (Rich)  │  streaming, diffs, banner
              │                 │ mascota.py        │  animación del banner
              │                 └───────────────────┘
              ▼
      ┌────────────────────────────────────────────────────────────┐
      │ nova/brain/ollama_client.py → Ollama local (num_ctx 8192)  │
      │ nova/brain/router.py        → Gemini opcional (fallback)   │
      │ nova/security.py            → check_command / check_path    │
      └────────────────────────────────────────────────────────────┘
```

### Flujo de un turno (`agent.py:103-166`)

1. `sesion.usuario(texto)` — el mensaje se marca **no podable** si abre la tarea.
2. Se arma el system prompt con `protocol.system_prompt(raiz, contexto_proyecto)`,
   que inyecta el catálogo de herramientas con sus firmas.
3. Bucle `for vuelta in range(MAX_VUELTAS=12)`:
   - `_pensar(system)` → streaming del modelo → `render`.
   - `protocol.extraer(respuesta)` → 0 o más `Llamada`.
   - Sin llamadas → el turno termina.
   - **Solo se ejecuta la primera llamada de cada respuesta** (decisión explícita:
     el modelo ve el resultado antes de decidir el siguiente paso).
   - Anti-bucle: huella `(nombre, args)`; a la segunda repetición se devuelve el
     mismo resultado con una advertencia; a la tercera se corta el turno. La
     huella se limpia cuando una herramienta mutante tiene éxito.
   - Toda llamada pasa antes por `_prohibido()`: si una regla `denegar` casa
     (y las prohibiciones valen también para `leer`), la herramienta no corre.
   - Si la herramienta tiene `muta=True`, `_autorizar()` consulta las reglas y,
     solo cuando el efecto es «preguntar», pide confirmación mostrando **el
     efecto real** (`_previsualizar()` genera el diff o el comando).
   - El resultado se guarda como turno `tool` con `para_el_modelo()`.
4. Al agotar las 12 vueltas se avisa y se devuelve el control.

### Compactación y poda de contexto (`session.py` + `compactacion.py`)

- Presupuesto: `num_ctx * 0.62` tokens (se reserva el resto para la respuesta).
- Coste por turno: `len(contenido) / 3.6 + 4`.
- Orden de sacrificio: (1) resultados de herramientas viejos, conservando los dos
  últimos; (2) recorte interior del turno más costoso conservando cabeza y cola;
  (3) eliminación de turnos podables. Nunca se tiran el primer mensaje del usuario
  ni el último.
- Al superar `presupuesto * 0.85`, `compactacion.py` pide un resumen estructurado,
  conserva el primer mensaje y los últimos `keep` turnos literalmente, e inserta
  la síntesis como mensaje `system` en el contexto.
- `Sesion.guardar()` conserva `turnos[]`, `resumen`, `corte` y `compactada`: el
  transcript original no se borra y el corte permite volver atrás.
- Si el modelo falla o no respeta la plantilla tras un reintento, se mantiene la
  sesión utilizable y se ejecuta la poda segura existente.

### Persistencia

`session.py:241-278` escribe `{id, raiz, modelo, creada, actualizada, turnos[]}` en
un JSON por sesión. `ultima_sesion()` y `sesiones_recientes()` alimentan
`--continue` y `/resume`.

### Límites conocidos de esta arquitectura

| Límite | Consecuencia |
|---|---|
| Permisos sin ámbito por agente | No se puede dar a un subagente un repertorio distinto |
| Poda sin resumen | Sesiones largas pierden requisitos y decisiones |
| `AGENTS.md` recortado a 700 caracteres | Las convenciones del proyecto casi no llegan |
| Sin recarga automática | Editar `novacode.json` a mano a mitad de sesión exige `/permitir` o reiniciar; `/cd` sí relee las reglas del proyecto nuevo |
| Una llamada por vuelta | Turnos con muchas lecturas independientes son lentos |
| Sin hooks | La UI y los tests dependen de `render` directamente |

### Preview web local

`tools.py` incluye `preview`: un `HTTPServer` temporal de una conexión a la vez,
acotado a una ruta dentro del proyecto y enlazado exclusivamente a `127.0.0.1`.
Rechaza symlinks en la ruta original (incluidos los componentes internos) antes
de resolverla y vuelve a validar con `lstat` todos los componentes justo antes
de servir cada archivo. Esto protege contra cambios cooperativos del árbol,
pero no pretende ser una sandbox contra un atacante local que gane una carrera
TOCTOU. `/preview off` y la salida del REPL lo detienen. No hay túneles públicos
ni dependencias nuevas; ngrok/cloudflared requieren autorización explícita y un
proveedor instalado.

## 2. Arquitectura objetivo

Mismos módulos, responsabilidades separadas. **No se reescribe en TypeScript ni
se adopta Effect**; se toman contratos de OpenCode y se implementan en Python.

```
config.py (nuevo)        ← opencode.json/jsonc + defaults + merge por capas
   │
   ├─▶ instructions.py (nuevo)   discovery de AGENTS.md (global, raíz, subdirs, extra)
   ├─▶ permissions.py (nuevo)    reglas (acción, recurso, efecto) + once/always/reject
   └─▶ tools.py                  catálogo + metadatos (action/resource por herramienta)
        │
agent.py ──▶ loop con estados: continuar | terminar | compactar | reintentar | abortar
        │
        ├─▶ session.py ──▶ compaction.py (nuevo)  resumen estructurado + cola literal
        └─▶ render.py    (sin cambios de interfaz; recibe eventos)
```

### Decisiones de diseño (y su motivo)

1. **`permissions.py` separado de `agent.py`.** La política se prueba sin
   terminal (`test_novacode_permissions.py`) y `agent.py` solo la consulta y
   pinta el resultado. Eso deja abierto el camino a un modo desatendido.
2. **Reglas evaluadas de la última a la primera** (equivalente a `findLast` de
   OpenCode): la regla más específica declarada al final gana. Es predecible y
   permite escribir excepciones después de la regla general.
3. **`compactacion.py` como módulo propio**, no dentro de `session.py`, porque
   implica una llamada al modelo y debe poder probarse con un guion fijo, igual
   que `agent.py` hoy.
4. **Instrucciones completas, con presupuesto explícito.** No se recorta a 700
   caracteres: se cargan completas y, si exceden un tope configurable, se avisa y
   se recorta por sección conservando las primeras.
5. **`session.py` conserva el formato JSON.** Migrar a SQLite no aporta nada a un
   CLI de un usuario y rompería `--resume`.
6. **`render.py` no cambia de API en la fase 1.** Los cambios de motor no deben
   obligar a tocar la mascota ni el banner.

### Qué se conserva sin tocar

- `protocol.py` (parser tolerante): es el activo más probado del proyecto.
- `tools.py` en su catálogo actual: se le añaden metadatos, no herramientas nuevas
  en la fase 1.
- `render.py`, `mascota.py`, `commands.py` y `cli.py` en lo funcional.
- `nova/brain/*` y `nova/security.py` como dependencias.

## 3. Riesgos arquitectónicos

| Riesgo | Mitigación |
|---|---|
| La compactación consume el mismo modelo y puede fallar | Si el resumen no respeta la plantilla, reintentar una vez con instrucción estricta y, si falla, caer a la poda actual (nunca dejar la sesión inutilizable) |
| Reglas de permiso mal configuradas permiten escrituras no deseadas | Validar el archivo de config al arrancar; error explícito ante una regla inválida; nunca interpretar silenciosamente |
| Duplicar estado entre `agent.py` y `session.py` | El estado del turno vive en `Estado`; `Sesion` solo guarda turnos y presupuesto |
| Cargar `AGENTS.md` completos infla el prompt | Tope configurable + aviso visible cuando se recorta |
