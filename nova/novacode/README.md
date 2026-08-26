# NovaCode

El agente de programación de Nova, en la terminal. Como Claude Code, pero
sobre el modelo local.

```bash
./novacode                      # sobre la carpeta actual
./novacode ~/dev/mi-proyecto
./novacode -p "¿dónde se valida el token?"    # una pregunta y sale
./novacode -c                   # retoma la última sesión de este proyecto
./novacode --auto               # sin preguntar (con el git limpio)
```

## Por qué existe

Nova ya sabía escribir código (`nova/workflows/code_loop.py`), buscarlo
(`nova/code/index.py`), ejecutarlo con guardas (`nova/computer`) y manejar
git (`nova/vcs`). Lo que faltaba era la **conversación** que ata todo eso:
pedir algo en una frase, ver qué mira el agente, aprobar cada cambio con su
diff delante y seguir tirando del hilo.

## Cómo funciona

```
tú  →  modelo  →  <tool>{"name":"leer",...}</tool>  →  ¿permiso?  →  resultado
                        ↑                                              │
                        └──────────────────────────────────────────────┘
```

| Módulo | Qué hace |
|---|---|
| `tools.py` | Las 10 herramientas. Catálogo cerrado |
| `protocol.py` | Cómo pide el modelo una herramienta y cómo se le entiende |
| `session.py` | La conversación y la poda de contexto |
| `agent.py` | El bucle, los permisos y las recuperaciones |
| `render.py` | Rich: streaming, diffs, confirmaciones |
| `commands.py` | Los comandos con barra |
| `cli.py` | El REPL |

## Las decisiones que importan

**Protocolo de texto, no tool calls nativas.** `qwen2.5-coder:7b` —el que
mejor programa de los que caben en 16 GB— no emite tool calls nativas de
Ollama; `qwen3:14b` sí, pero ocupa el doble. Atarse a las nativas obligaba a
elegir entre el mejor modelo de código y la mitad de la RAM. El protocolo de
texto funciona con los dos, y con Gemini de respaldo. Las nativas se aceptan
igual si llegan.

**Permiso sobre el efecto, no sobre la intención.** Antes de `editar` se
calcula el resultado y se enseña el diff de verdad, no un «voy a editar
auth.py». Aprobar a ciegas no es aprobar. `leer`, `buscar` y `listar` no
preguntan; `editar`, `escribir` y `ejecutar`, siempre.

**El modelo no hace cuentas.** En una prueba dio 204.000 × 1,19 = 245.760 en
vez de 242.760, con el procedimiento explicado y bien: el razonamiento
estaba bien y la multiplicación no. Por eso existe `calcular`, que evalúa
sobre el AST —nunca `eval`, que sobre texto del modelo es ejecución
arbitraria disfrazada de calculadora— y por eso el prompt le prohíbe
calcular de cabeza.

**El proyecto es una frontera.** Todo se resuelve contra la carpeta de
trabajo y nada puede salirse: `../../etc/passwd` se rechaza, igual que
`/etc/passwd`.

**El contexto se poda perdiendo detalle antes que estructura.** Con
`num_ctx` en 8192, una sola lectura se come media ventana. Primero se
sustituyen los resultados viejos por marcas, luego se recorta por dentro lo
más gordo, y solo como último recurso se tiran turnos enteros. El primer
mensaje y el último no se tocan nunca: dicen para qué se está haciendo todo
esto y qué se está haciendo ahora.

## Concesiones al modelo pequeño

Un 7B falla de formas concretas y repetidas. Estas ya están cubiertas:

- **Anuncia en vez de actuar** («voy a leer el archivo…» sin el bloque). Se
  arregla con el formato al final del prompt, un ejemplo, y una regla
  explícita. Con el formato arriba fallaba; abajo acierta.
- **Se inventa el nombre de la herramienta** (`leer_archivo`,
  `ejecutar_comando`). Se rescata por prefijo y por distancia, exigiendo que
  compartan el principio: `instalar` NO se convierte en `listar`.
- **Mete el nombre en los argumentos**: `{"name": "test.py", "args":
  {"accion": "ejecutar"}}`. Se endereza.
- **Se atasca repitiendo la misma llamada.** A la segunda se le avisa, a la
  tercera se corta el turno. Un cambio en disco borra el contador: correr
  los tests *después* de arreglar no es una repetición.

Aun así, el modelo no siempre acierta el arreglo a la primera. Por eso se
aprueba cada cambio y por eso `ejecutar` existe: para que el agente compruebe
su propio trabajo en vez de dar por bueno lo que escribió.

## Comandos

`/help` `/clear` `/context` `/model` `/cd` `/index` `/files` `/diff`
`/status` `/tools` `/auto` `/resume` `/save` `/exit`

`/index` indexa el proyecto para que `buscar_codigo` busque por significado;
sin él, `buscar` sigue funcionando por texto.

Ctrl-C corta lo que esté haciendo y vuelve al prompt. Ctrl-D sale. Un Enter
en vacío no hace nada — que parezca obvio no quita que la primera versión
cerrase la sesión con él. Las sesiones se guardan solas
en `data/novacode/` y se retoman con `/resume`.

## Al añadir una herramienta

Se registra en `tools.py` con su firma, su descripción y `muta=True` si
escribe. La firma va al system prompt tal cual, así que tiene que ser algo
que un 7B pueda copiar sin pensar: nombres cortos, argumentos obvios, sin
opcionales raros.
