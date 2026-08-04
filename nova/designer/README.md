# Nova Designer — diseño 3D conversacional

Convierte a Nova en un asistente de diseño 3D: describes un objeto, ella genera
conceptos, los pasa a malla 3D, abre Blender y obedece órdenes habladas hasta
que exportas el STL.

Todo local. Nada sale del equipo.

```
Usuario: Diseña un soporte para persianas.
Nova:    Estoy generando 4 conceptos… (78 s)
Usuario: Usa el concepto 3.
Nova:    Concepto 3 seleccionado. ¿Lo convierto en 3D?
Usuario: Convierte eso en 3D.
Nova:    Modelo generado y abierto en Blender. (26 s)
Usuario: Gíralo 45 grados.        Nova: Hecho, girado 45° a la derecha.
Usuario: Aluminio negro.          Nova: Hecho, material cambiado a aluminio negro.
Usuario: Exporta STL.             Nova: Exportado. Está listo para el laminador.
```

## Lo primero: no rompe nada

El módulo es **aditivo y reversible**. Con `ENABLE_DESIGNER=false` Nova es
exactamente la de antes. Las 151 pruebas que ya existían siguen pasando, y
`tests/test_designer.py` empieza precisamente comprobando eso: que las tools
originales siguen ahí, que ninguna choca y que la migración de base de datos no
toca las tablas anteriores.

Lo pesado (torch, diffusers, TripoSR) **no vive en el entorno de Nova**: está en
`~/.nova-designer`, con su propio intérprete, y se le habla por HTTP o por
subproceso. Si mañana borras esa carpeta, Nova arranca igual.

## Instalación

```bash
./scripts/install_designer.sh        # ~7 GB entre modelos y dependencias
grep -A99 'DISEÑO 3D' .env.example >> .env
./start_designer.sh --doctor         # comprobar
```

Blender se instala aparte, desde [blender.org](https://www.blender.org/download/)
(probado con 4.5 LTS). Si lo pones en otro sitio, indica la ruta en
`BLENDER_PATH`.

## Las diez etapas

| Etapa | Qué hace | Dónde vive |
|---|---|---|
| 1 · Conceptos | texto o boceto → imágenes de producto | `concept/` |
| 2 · Imagen → 3D | TripoSR genera la malla | `image_to_3d/` |
| 3 · Blender | control interactivo por voz | `blender_bridge/` |
| 4 · Visor | captura tras cada acción; WebGL opcional | `viewer/` |
| 5 · Historial | proyectos que sobreviven a los reinicios | `history.py` |
| 6 · Tareas | cola en segundo plano | `tasks.py` |
| 7 · Seguridad | rutas validadas, sin código arbitrario | `paths.py` + addon |
| 8 · Rendimiento | MPS, carga perezosa, un worker | transversal |
| 9 · API local | endpoints HTTP | `nova/api/server.py` |
| 10 · Conversación | contexto entre turnos | `facade.py` + `history.py` |

## Vocabulario

Las órdenes las traduce un parser determinista (`blender_bridge/commands.py`),
no el modelo. «Zoom x2» acerca exactamente al doble, siempre.

**Cámara** · gira 30 grados · gira a la derecha/izquierda/arriba/abajo · zoom x2 ·
aléjate · acércame la parte inferior · vista frontal, lateral, superior,
isométrica · centra el objeto

**Modelo** · escala al 50% · aumenta el grosor a 3 mm · redondea los bordes ·
duplica la pieza · oculta esta pieza · muestra todas · separa las piezas ·
vista explotada

**Materiales** · aluminio negro · aluminio · acero · plástico mate/negro/brillante ·
madera oscura/clara · vidrio · goma · latón · cobre · cambia el color a rojo
(y once colores más)

**Luz y render** · iluminación cálida, fría, suave, dramática, de estudio ·
render rápido · render realista · fondo transparente · render 4K

**Exportar** · exporta STL · exporta OBJ · exporta GLB

Si una orden no encaja con nada, Nova lo dice y ofrece la lista. No adivina:
girar 90 grados cuando pediste otra cosa es peor que un «no te he entendido».

## Cómo hablan las piezas

```
Nova (voz)  ──tools──▶  designer/facade.py
                            │
              ┌─────────────┼──────────────┐
              ▼             ▼              ▼
        concept/       image_to_3d/   blender_bridge/
         (HTTP)        (subproceso)      (HTTP)
              │             │              │
              ▼             ▼              ▼
        sd_server.py    run.py         Blender
        ~/.nova-designer/designer-venv   addon_server.py
        (torch, fuera del venv de Nova)
```

Lo pesado va a la cola (`tasks.py`) y responde al momento: «voy con ello, te
aviso». Lo instantáneo —girar, materiales— se ejecuta directo, porque encolarlo
haría que la respuesta llegara después de la frase.

## Decisiones que conviene conocer

**El puente no ejecuta código.** Nova manda `{"action": "camera_orbit",
"params": {...}}` contra un catálogo cerrado de 26 acciones. Un modelo que
alucine `import os; os.system(...)` no tiene por dónde entrar. Es también la
razón de no depender de BlenderGPT, que sí genera y ejecuta scripts.

**La cámara es un objeto de escena**, no la vista del viewport, y vive en
coordenadas esféricas. Así «gira 30 grados» es reproducible, el render coincide
con lo que ves, y veinte giros seguidos no acumulan error.

**Blender se queda abierto** entre órdenes y su token se persiste en
`data/designer/bridge.json`. Si reinicias Nova con Blender abierto, retoma la
misma sesión en vez de volver a abrirlo todo.

**Un proyecto no es una sesión.** Una sesión de Nova dura horas; un diseño dura
días. Por eso los proyectos viven en sus propias tablas y al arrancar Nova te
ofrece seguir con el que dejaste a medias.

**Nada se sobrescribe en silencio.** Si el archivo existe, se numera; para
pisarlo hace falta confirmación explícita por el mismo canal que usa el resto
de Nova.

## Backend de imágenes

El cliente habla **la API de AUTOMATIC1111** (`/sdapi/v1/txt2img`), que
implementan también Forge, reForge y SD.Next. Si tienes tu WebUI abierto en el
7860, Nova usa el tuyo con tus modelos.

Si no responde, Nova levanta su propio servidor en el 7861 con esa misma API,
por `diffusers`. Existe porque **una instalación limpia de A1111 hoy no
termina**: clona `Stability-AI/stablediffusion`, que ya no existe en GitHub
(404). El contrato es idéntico, así que el día que arregles tu A1111 no hay que
cambiar nada.

## Rendimiento en este equipo (Apple Silicon)

| Operación | Tiempo |
|---|---|
| Concepto 512×512, 25 pasos | ~38 s (MPS) |
| Cuatro conceptos | ~78 s |
| Imagen → malla (TripoSR, mc 256) | ~26 s |
| Orden de cámara o material | < 0,2 s |
| Captura del viewport | ~0,3 s (con ventana) |
| Render EEVEE 1280×720 | ~2 s |
| Abrir Blender con el puente | ~1,5 s |

Un solo worker a propósito: SD, TripoSR y Cycles compiten por los mismos
núcleos, y dos a la vez tardan más que dos seguidas — además de dejar sin CPU
al audio de la conversación.

## API local

Con `ENABLE_API=true`, además de los endpoints que ya había:

```
POST /designer/concept          {brief, count, style, name, wait}
POST /designer/image-to-3d      {image?, format, wait}
POST /designer/blender/command  {command}          ← lenguaje natural
POST /designer/render           {engine, width, height, transparent}
POST /designer/export           {format, path?}
GET  /designer/session          proyecto, operaciones, tareas y estado
GET  /designer/tasks            progreso de la cola
```

Lo pesado devuelve `task_id`; el progreso se consulta en `/designer/tasks`.

## Diagnóstico

```bash
./start_designer.sh --doctor    # estado de las diez etapas
```

O desde la conversación: «Nova, ¿cómo está el diseñador?» (`nova_design` con
`action='status'`).

Registros en `logs/`: `designer.log`, `blender.log`, `concept.log`,
`image3d.log`. Rotan a los 5 MB, cinco archivos de historia.

## Límites conocidos

- **La calidad del 3D depende del concepto.** TripoSR reconstruye lo que ve en
  una imagen: un concepto con el objeto de frente, entero y sobre fondo neutro
  da una malla decente; uno artístico o recortado da un bulto. Si la malla sale
  mal, suele arreglarse pidiendo otro concepto, no otro modelo.
- **La malla no es CAD.** Sirve para visualizar, imprimir prototipos y decidir
  forma. Para una pieza con tolerancias, exporta el STL y remátalo en un CAD.
- **Cycles va por CPU** en este módulo. Un render realista tarda minutos; por
  eso va a la cola.
- **El visor WebGL abre `.glb`**, no `.obj` ni `.stl`.
- **Sin ventana** (`headless`) no hay contexto OpenGL: la captura cae a un
  render EEVEE, más lento. Es el camino que usan los tests.

## Detalle operativo

Si tocas `blender_bridge/addon_server.py` o `catalog.py`, **reinicia Blender**:
el addon se carga al abrir el proceso, y un Blender que lleva horas abierto
sigue ejecutando el código de cuando arrancó. Se cierra con
`./start_designer.sh --stop` o pidiéndole a Nova que cierre Blender.
