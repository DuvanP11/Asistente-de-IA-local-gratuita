# nova/healing — autodiagnóstico y reparación

Nova mide su propio estado, diagnostica lo que falla, propone una
reparación, la prueba y la revierte si empeora las cosas.

El paquete es **opcional**: si falla al importarse, Nova arranca igual y lo
único que se pierde es saber cómo está. Igual que `nova/designer`.

## El ciclo

```
MONITOREAR → DETECTAR → DIAGNOSTICAR → PLANIFICAR → RESPALDAR →
REPARAR → PROBAR → VALIDAR → CONFIRMAR / ROLLBACK
```

Cada flecha puede negarse a avanzar, y ahí está casi todo el valor.

| Módulo | Qué hace |
|---|---|
| `probes.py` | 23 sondas de solo lectura sobre 17 áreas |
| `health.py` | Score ponderado, estado, histéresis, tendencia |
| `diagnosis.py` | Reglas → causa, reparación, riesgo, confianza |
| `ledger.py` | Memoria de incidentes: qué funcionó la vez pasada |
| `allowlist.py` | Qué puede tocar el reparador. Todo lo demás pide permiso |
| `catalog.py` | Reparaciones **tipadas**. Funciones, no comandos |
| `backup.py` | Snapshot con hash + manifiesto, y vuelta atrás exacta |
| `verify.py` | Batería post-reparación |
| `breaker.py` | Circuit breaker persistido |
| `repair.py` | El orquestador del ciclo |
| `sandbox.py` | Copia desechable del código para probar parches |
| `selfmod.py` | Nova lee su código y **propone** parches probados |
| `audit.py` | JSONL por día en `logs/self_healing/` |

## Las tres decisiones que sostienen todo

**1. El modelo no escribe acciones, las elige.** Elige un `id` del
`catalog.py` y unos parámetros. No hay ninguna ruta por la que texto
generado por el modelo llegue a un shell. `shell=True` no aparece en el
paquete y hay un test que lo comprueba por AST.

**2. Prohibido gana sobre permitido.** La allowlist mira primero la lista
negra. `config/` está autorizado pero `config/api_keys.json` no, y ese orden
es lo que hace que "autorizar una carpeta" no signifique "autorizar sus
secretos".

**3. Que no dé error no es que funcione.** Tras reparar se corre `verify` y,
si falla cualquier prueba crítica, se revierte. El camino de rollback es tan
normal como el de éxito.

## Configuración

```bash
SELF_HEALING_ENABLED=true
SELF_HEALING_AUTO_REPAIR=false   # arranca sin tocar nada
AUTO_REPAIR_MAX_RISK=LOW         # HIGH y CRITICAL siempre piden persona
MAX_REPAIR_ATTEMPTS=3
MAX_ROLLBACKS=2
MAX_SAME_ERROR=3
SELF_HEALING_INTERVAL=300
SELF_HEALING_HISTERESIS=2        # lecturas malas seguidas antes de creerlo
```

## Uso

```bash
./.venv/bin/python scripts/salud.py health         # score y estado
./.venv/bin/python scripts/salud.py diagnose       # qué falla y por qué
./.venv/bin/python scripts/salud.py repair --seco  # qué haría
./.venv/bin/python scripts/salud.py repair --confirmar
./.venv/bin/python scripts/salud.py rollback
./.venv/bin/python scripts/salud.py repair_status  # circuit breaker
./.venv/bin/python scripts/salud.py allowlist      # qué puede tocar
./.venv/bin/python scripts/salud.py proponer nova/x.py "el problema"
```

Por voz: la tool `nova_health` con `check`, `diagnose`, `repair`, `status`,
`rollback`, `report`, `history`.

En el navegador: `/health?token=…` del dashboard.

## Al añadir una sonda o una reparación

- Una sonda **no escribe nada** y devuelve `UNKNOWN` si no puede medir.
  `UNKNOWN` no es `CRITICAL`: no medir no es medir mal.
- No uses `importlib.util.find_spec()` en una sonda. Toma el lock del módulo
  y, corriendo en el pool de hilos mientras Nova importa, provoca un
  `_DeadlockError`. Para comprobar un módulo: leer y `compile()`. Para un
  paquete: `importlib.metadata.distributions()`.
- Una reparación declara en `planificar()` lo que va a tocar, y no toca nada
  más. Si su efecto se regenera solo, ponle `respaldar=False`.
- Toda reparación de riesgo `HIGH` lleva `siempre_confirmar=True`.
- En los tests, usa el fixture `temp_home`. Sin él, el test escribe en el
  ledger y los backups reales de Nova.

## Referencias

Ideas adaptadas, no código copiado:

- [`psyduckler/self-healing-agents`](https://github.com/psyduckler/self-healing-agents) (MIT) — motor de riesgo con umbrales, base de fixes conocidos.
- [`EXboys/agent-doctor`](https://github.com/EXboys/agent-doctor) (MIT) — "backup primero, sin shell libre, secretos redactados", reglas de reparación tipadas.
- [`jalpatel11/Self-Healing-SRE-Agent`](https://github.com/jalpatel11/Self-Healing-SRE-Agent) (Apache-2.0) — tope de iteraciones, puertas de validación antes de proponer.
- [`Sibyl-Research-Team/AutoResearch-SibylSystem`](https://github.com/Sibyl-Research-Team/AutoResearch-SibylSystem) — extraer lecciones de cada incidente.
- [`trivedikavya/Self-Healing-AI-System`](https://github.com/trivedikavya/Self-Healing-AI-System) — detectar → diagnosticar → reparar como flujo de agentes.
