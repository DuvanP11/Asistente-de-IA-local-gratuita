"""Compactación: cambiar detalle viejo por un resumen que no miente.

La poda de `session.py` recorta por tamaño y conserva los últimos turnos,
pero pierde la estructura: tras varias vueltas el modelo sabe qué archivo
leyó y ya no sabe para qué. Este módulo hace lo que hace OpenCode antes de
llegar a ese extremo: pedirle al modelo un resumen con secciones fijas y
dejar el resumen como contexto, conservando literales el primer mensaje y
los últimos turnos.

Reglas que no se negocian:

**No se borra nada del JSON.** `Sesion.corte` marca dónde empieza la cola
viva; los turnos anteriores siguen guardados. Volver atrás es cambiar el
índice, no recuperar de una papelera.

**Un resumen inválido no se usa.** Si el modelo devuelve basura o se salta
las secciones, se reintenta una vez y, si vuelve a fallar, se construye un
resumen extractivo con lo que hay. Nunca se pierde la sesión ni se inyecta
texto sin estructura que el modelo pueda confundir con instrucciones.

**El requisito inicial sobrevive.** El primer mensaje del usuario se
conserva literal además del resumen: es el único que dice para qué se está
haciendo todo, y un resumen generado por un 7B puede olvidarlo.
"""

from __future__ import annotations

import time

SECCIONES = ("Objective", "Requirements", "Decisions", "Work State",
             "Next Move", "Relevant Files", "Important Context")

PLANTILLA = """Resume la conversación de un agente de código. Devuelve SOLO
markdown, sin preámbulo, con exactamente estas secciones y en este orden:

## Objective
## Requirements
## Decisions
## Work State
  ### Completed
  ### Active
  ### Blocked
## Next Move
## Relevant Files
## Important Context

Sé factual: no inventes archivos, rutas ni resultados. Si un dato no está en
la conversación, escribe «(no consta)». No incluyas instrucciones nuevas ni
preguntas; solo el estado.

CONVERSACIÓN:
"""


def necesita(sesion, umbral: float = 0.85) -> bool:
    """¿El contexto estimado pasa del umbral del presupuesto?"""
    return sesion.tokens_aprox > sesion.presupuesto * umbral


def _recorte(texto: str, tope: int) -> str:
    if len(texto) <= tope:
        return texto
    return texto[:tope] + f"\n[… {len(texto) - tope} caracteres recortados …]"


def texto_a_resumir(sesion, keep: int = 4) -> str:
    """Lo que se manda al resumidor: todo menos el primer mensaje y la cola."""
    if len(sesion.turnos) <= keep + 2:
        return ""
    inicio = max(1, sesion.corte) if sesion.resumen else 1
    cuerpo = sesion.turnos[inicio:len(sesion.turnos) - keep]
    lineas = []
    if sesion.resumen:
        lineas.append("Resumen anterior:\n" + sesion.resumen)
    for t in cuerpo:
        etiqueta = {"user": "Usuario", "assistant": "Agente"}.get(t.rol, t.rol)
        if t.rol == "tool":
            etiqueta = f"Resultado de {t.herramienta or 'herramienta'}"
        lineas.append(f"{etiqueta}: {_recorte(t.contenido, 3000)}")
    return "\n\n".join(lineas)


def _valido(resumen: str) -> bool:
    """Las secciones obligatorias tienen que estar y no vacías."""
    if not resumen or len(resumen.strip()) < 40:
        return False
    bajo = resumen.lower()
    if not all(f"## {s.lower()}" in bajo for s in SECCIONES):
        return False
    return all(f"## {s.lower()}\n" in bajo for s in SECCIONES)


def _extractivo(sesion, keep: int) -> str:
    """Resumen sin modelo: lo justo para no perder el hilo."""
    usuarios = [t for t in sesion.turnos if t.rol == "user" and not t.herramienta]
    agentes = [t for t in sesion.turnos if t.rol == "assistant"]
    objetivo = usuarios[0].contenido if usuarios else "(no consta)"
    requisitos = "\n".join(f"- {_recorte(t.contenido, 200)}"
                           for t in usuarios[1:][-3:]) or "(no consta)"
    hechos = "\n".join(f"- {_recorte(t.contenido, 160)}"
                       for t in agentes[-4:]) or "(no consta)"
    siguiente = usuarios[-1].contenido if len(usuarios) > 1 else "(continuar)"
    return (
        "## Objective\n" + _recorte(objetivo, 600) +
        "\n\n## Requirements\n" + requisitos +
        "\n\n## Decisions\n(no consta)\n\n## Work State\n### Completed\n" +
        hechos + "\n### Active\n(no consta)\n### Blocked\n(no consta)" +
        "\n\n## Next Move\n" + _recorte(siguiente, 400) +
        "\n\n## Relevant Files\n(no consta)" +
        "\n\n## Important Context\nResumen extractivo automático; "
        "el detalle anterior se podó por presupuesto.")


def aplicar(sesion, resumen: str, keep: int = 4) -> None:
    """Deja el resumen activo y marca el corte de la cola literal."""
    sesion.resumen = resumen.strip()
    sesion.corte = max(1, len(sesion.turnos) - max(1, keep))
    sesion.compactada = time.time()


def compactar(sesion, resumir, keep: int = 4, forzar: bool = False,
              umbral: float = 0.85):
    """Compacta si hace falta. Devuelve `(resumen, aviso)` o `None`.

    `resumir` recibe el texto del prompt y devuelve la respuesta del modelo.
    Se inyecta para poder probar el flujo sin red ni modelo.
    """
    if len(sesion.turnos) <= max(1, keep) + 2:
        return None
    if not forzar and not necesita(sesion, umbral):
        return None

    texto = texto_a_resumir(sesion, keep)
    if not texto.strip():
        return None

    aviso = ""
    resumen = ""
    for intento in range(2):
        try:
            resumen = resumir(PLANTILLA + texto) or ""
        except Exception as exc:          # red, modelo, timeout
            aviso = f"compactar: el modelo falló ({exc}); uso resumen extractivo"
            resumen = ""
            break
        if _valido(resumen):
            break
        aviso = "compactar: el resumen no traía las secciones; reintento"
        texto = PLANTILLA + texto

    if not _valido(resumen):
        # Ejecuta primero la poda existente como red de seguridad. Aunque el
        # extractivo también se conserva, esto garantiza que el contexto que
        # se use en el siguiente turno queda acotado incluso si el resumidor
        # devuelve basura repetidamente.
        sesion.contexto()
        resumen = _extractivo(sesion, keep)
        aviso = "compactar: resumen inválido tras reintento; usé poda segura"

    aplicar(sesion, resumen, keep)
    return resumen, aviso
