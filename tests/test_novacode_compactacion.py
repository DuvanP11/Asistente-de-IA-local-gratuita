"""Criterios de aceptación de la compactación de FluxCode."""

from __future__ import annotations

import json


PLANTILLA_VALIDA = """## Objective
Mantener la tarea

## Requirements
- conservar el requisito inicial

## Decisions
- usar resumen estructurado

## Work State
### Completed
- lectura hecha
### Active
- compactar contexto
### Blocked
(no consta)

## Next Move
Continuar con la tarea

## Relevant Files
- app.py

## Important Context
- contexto de prueba
"""


def _sesion(tmp_path, presupuesto=100):
    from nova.novacode.session import Sesion

    sesion = Sesion(tmp_path, modelo="prueba", max_tokens_contexto=200)
    sesion.presupuesto = presupuesto
    sesion.usuario("REQUISITO INICIAL: arreglar app.py sin romper los tests")
    return sesion


def _llenar(sesion, cantidad=6):
    for indice in range(cantidad):
        sesion.asistente(f"decisión {indice}: revisar app.py")
        sesion.herramienta("leer", f"salida antigua {indice} " + "x" * 80)
        sesion.usuario(f"paso actual {indice}")


def test_dispara_al_superar_el_85_por_ciento_y_no_antes(tmp_path):
    from nova.novacode import compactacion

    sesion = _sesion(tmp_path, presupuesto=100)
    sesion.asistente("x" * 200)
    assert not compactacion.necesita(sesion)
    sesion.asistente("x" * 200)
    assert compactacion.necesita(sesion)


def test_usa_plantilla_y_conserva_cola_literal_y_originales(tmp_path):
    from nova.novacode import compactacion

    sesion = _sesion(tmp_path)
    _llenar(sesion)
    originales = [turno.contenido for turno in sesion.turnos]
    llamadas = []

    resultado = compactacion.compactar(
        sesion, lambda prompt: llamadas.append(prompt) or PLANTILLA_VALIDA,
        keep=2, forzar=True)

    assert resultado and not resultado[1]
    assert len(llamadas) == 1
    assert all(seccion in llamadas[0] for seccion in compactacion.SECCIONES)
    contexto = json.dumps(sesion.contexto(), ensure_ascii=False)
    assert "REQUISITO INICIAL: arreglar app.py sin romper los tests" in contexto
    assert "paso actual 5" in contexto and "salida antigua 5" in contexto
    assert "paso actual 0" not in contexto
    assert [turno.contenido for turno in sesion.turnos] == originales
    assert sesion.corte == len(sesion.turnos) - 2


def test_tres_compactaciones_conservan_requisito_y_cola(tmp_path):
    from nova.novacode import compactacion

    sesion = _sesion(tmp_path)
    resumenes = iter([PLANTILLA_VALIDA, PLANTILLA_VALIDA, PLANTILLA_VALIDA])
    for ronda in range(3):
        _llenar(sesion, 3)
        compactacion.compactar(sesion, lambda prompt: next(resumenes),
                               keep=2, forzar=True)
        sesion.usuario(f"cola final {ronda}")

    contexto = json.dumps(sesion.contexto(), ensure_ascii=False)
    assert "REQUISITO INICIAL: arreglar app.py sin romper los tests" in contexto
    assert "cola final 2" in contexto
    assert sesion.resumen.startswith("## Objective")


def test_resumen_basura_reintenta_y_hace_fallback_seguro(tmp_path):
    from nova.novacode import compactacion

    sesion = _sesion(tmp_path)
    _llenar(sesion)
    respuestas = iter(["basura", "tampoco sirve"])
    resultado = compactacion.compactar(
        sesion, lambda prompt: next(respuestas), keep=2, forzar=True)

    assert resultado and "reintento" in resultado[1]
    assert resultado[0].startswith("## Objective")
    assert all(f"## {seccion}" in resultado[0]
               for seccion in compactacion.SECCIONES if seccion != "Work State")
    assert "### Completed" in resultado[0]
    assert "REQUISITO INICIAL" in json.dumps(sesion.contexto())


def test_corte_y_resumen_sobreviven_al_json(tmp_path, monkeypatch):
    from nova.novacode import compactacion, session

    monkeypatch.setattr(session, "_carpeta_sesiones", lambda: tmp_path)
    sesion = _sesion(tmp_path)
    _llenar(sesion)
    compactacion.compactar(sesion, lambda prompt: PLANTILLA_VALIDA,
                           keep=2, forzar=True)
    ruta = sesion.guardar()
    datos = json.loads(ruta.read_text(encoding="utf-8"))

    assert datos["resumen"].startswith("## Objective")
    assert datos["corte"] == sesion.corte
    assert len(datos["turnos"]) == len(sesion.turnos)
    cargada = session.Sesion.cargar(sesion.id)
    assert cargada and cargada.corte == sesion.corte
    assert cargada.resumen == sesion.resumen


def test_comando_compactar_fuerza_la_compactacion(tmp_path, monkeypatch):
    from nova.novacode import commands
    from nova.novacode.agent import Agente

    agente = Agente(tmp_path, modelo="prueba")
    _llenar(agente.sesion, 4)
    llamado = []
    monkeypatch.setattr(agente, "compactar",
                        lambda forzar=False: llamado.append(forzar) or True)

    commands.ejecutar(agente, "/compactar")
    assert llamado == [True]
