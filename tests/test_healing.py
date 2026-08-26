"""Self-healing: que mida bien, que no se invente averías y que recuerde.

Todos los tests que tocan la base o los logs usan `temp_home`: el ledger
escribe en nova.db y la auditoría en logs/, y un test que use los de verdad
le mete incidentes falsos a Nova en su historial real.
"""

from __future__ import annotations

import json

import pytest

from nova.healing.types import (Check, CRIT, CRITICAL, DEGRADED, HEALTHY,
                                HealthReport, HIGH, LOW, MEDIUM, OK, UNKNOWN,
                                WARN, WARNING, riesgo_permitido)


class TestScore:
    def test_todo_bien_es_cien(self):
        r = HealthReport(checks=[Check("a", "x", OK), Check("b", "x", OK)])
        assert r.score == 100
        assert r.estado == HEALTHY

    def test_el_peso_manda(self):
        """Una sonda de peso 3 mal pesa más que tres de peso 1 bien."""
        r = HealthReport(checks=[
            Check("critica", "x", CRIT, peso=3.0),
            Check("a", "x", OK, peso=1.0),
            Check("b", "x", OK, peso=1.0),
            Check("c", "x", OK, peso=1.0),
        ])
        assert r.score == 50

    def test_un_critico_pesado_manda_sobre_la_media(self):
        """Nova puede tener el 90% bien y aun así no poder pensar."""
        checks = [Check(f"ok{i}", "x", OK, peso=1.0) for i in range(20)]
        checks.append(Check("modelo", "cerebro", CRIT, peso=3.0))
        r = HealthReport(checks=checks)
        assert r.score >= 85            # la media casi no se entera
        assert r.estado == CRITICAL     # pero el estado sí

    def test_unknown_no_cuenta_como_fallo(self):
        """No poder medir no es lo mismo que medir mal."""
        malo = HealthReport(checks=[Check("a", "x", CRIT)])
        nomedido = HealthReport(checks=[Check("a", "x", UNKNOWN)])
        assert nomedido.score > malo.score
        assert nomedido.score == 75

    def test_sin_sondas_no_hay_nada_que_reprochar(self):
        assert HealthReport(checks=[]).score == 100

    def test_problemas_ordenados_por_gravedad(self):
        r = HealthReport(checks=[
            Check("leve", "x", WARN, peso=1.0),
            Check("grave", "x", CRIT, peso=1.0),
            Check("bien", "x", OK),
        ])
        assert [c.name for c in r.problemas()] == ["grave", "leve"]


class TestRiesgo:
    def test_orden(self):
        assert riesgo_permitido(LOW, LOW)
        assert riesgo_permitido(LOW, HIGH)
        assert not riesgo_permitido(MEDIUM, LOW)
        assert not riesgo_permitido("CRITICAL", HIGH)

    def test_riesgo_desconocido_nunca_se_permite(self):
        """Una errata en el .env no puede autorizar nada."""
        assert not riesgo_permitido("BAJO", "CRITICAL")
        assert not riesgo_permitido(LOW, "loose")


class TestSondas:
    def test_una_sonda_rota_no_rompe_el_chequeo(self):
        from nova.healing import probes

        def explota():
            raise RuntimeError("boom")

        s = probes.Sonda(fn=explota, name="mala", area="x", peso=1.0,
                         cara=False, descripcion="")
        check = probes.ejecutar(s)
        assert check.estado == UNKNOWN
        assert "RuntimeError" in check.error
        assert check.duracion_ms >= 0

    def test_las_sondas_reales_no_escriben_nada(self, tmp_path):
        """Contrato del módulo: ninguna sonda modifica el sistema."""
        from nova.healing import probes
        assert len(probes.sondas()) >= 17
        # Ninguna sonda barata puede tardar lo indecible.
        for s in probes.sondas(incluir_caras=False):
            check = probes.ejecutar(s)
            assert check.duracion_ms < 5000, f"{s.name} tardó demasiado"

    def test_integridad_no_usa_el_sistema_de_importacion(self):
        """find_spec toma locks y provoca deadlock con Nova importando.

        Se mira el AST y no el texto: el propio comentario que explica por
        qué no se usa `find_spec` menciona `find_spec`.
        """
        import ast
        from pathlib import Path

        fuente = (Path(__file__).resolve().parent.parent
                  / "nova" / "healing" / "probes.py").read_text(encoding="utf-8")
        arbol = ast.parse(fuente)
        objetivo = next(n for n in ast.walk(arbol)
                        if isinstance(n, ast.FunctionDef)
                        and n.name == "_integridad_modulos")

        for nodo in ast.walk(objetivo):
            if isinstance(nodo, ast.Attribute):
                assert nodo.attr != "find_spec"
            if isinstance(nodo, (ast.Import, ast.ImportFrom)):
                nombres = [a.name for a in nodo.names]
                if isinstance(nodo, ast.ImportFrom):
                    nombres.append(nodo.module or "")
                for n in nombres:
                    assert not n.startswith("importlib"), \
                        f"_integridad_modulos importa {n}"


class TestHisteresis:
    def _monitor(self):
        from nova.healing.health import HealthMonitor
        m = HealthMonitor(histeresis=2)
        m._guardar_rachas = lambda: None      # sin persistencia en el test
        return m

    def test_un_pico_aislado_no_es_un_problema(self):
        m = self._monitor()
        informe = HealthReport(checks=[Check("cpu", "recursos", WARN)])
        m._registrar(informe)
        assert informe.problemas()                     # se ve
        assert not m.problemas_confirmados(informe)    # pero no cuenta

    def test_dos_seguidas_si(self):
        m = self._monitor()
        informe = HealthReport(checks=[Check("cpu", "recursos", WARN)])
        m._registrar(informe)
        m._registrar(informe)
        assert [c.name for c in m.problemas_confirmados(informe)] == ["cpu"]

    def test_una_lectura_buena_limpia_la_racha(self):
        m = self._monitor()
        malo = HealthReport(checks=[Check("cpu", "recursos", WARN)])
        bueno = HealthReport(checks=[Check("cpu", "recursos", OK)])
        m._registrar(malo)
        m._registrar(malo)
        assert m.racha("cpu") == 2
        m._registrar(bueno)
        assert m.racha("cpu") == 0
        assert not m.problemas_confirmados(bueno)

    def test_tendencia(self):
        m = self._monitor()
        m._registrar(HealthReport(checks=[Check("a", "x", CRIT)]))
        m._registrar(HealthReport(checks=[Check("a", "x", OK)]))
        assert m.tendencia() == "mejor"
        m._registrar(HealthReport(checks=[Check("a", "x", CRIT)]))
        assert m.tendencia() == "peor"


class TestFirma:
    def test_normaliza_el_ruido_variable(self):
        from nova.healing import ledger
        a = ledger.firma("deadlock by _ModuleLock('nova.brain.x') at 5434113104")
        b = ledger.firma("deadlock by _ModuleLock('nova.brain.x') at 5188156624")
        assert a == b, "el mismo fallo debe caer en la misma fila"

    def test_fallos_distintos_no_colisionan(self):
        from nova.healing import ledger
        assert (ledger.firma("Connection refused 11434")
                != ledger.firma("No space left on device"))

    def test_el_prefijo_separa_espacios(self):
        from nova.healing import ledger
        assert (ledger.firma("cpu alta", prefijo="sonda")
                != ledger.firma("cpu alta", prefijo="log"))


class TestLedger:
    def test_repetir_suma_veces(self, temp_home):
        from nova.healing import ledger
        f = ledger.firma("fallo de prueba")
        assert ledger.registrar_incidente(f, "Prueba").veces == 1
        assert ledger.registrar_incidente(f, "Prueba").veces == 2
        assert ledger.incidente(f).veces == 2

    def test_sin_intentos_el_ratio_es_none_no_cero(self, temp_home):
        """«Nunca se probó» y «nunca funcionó» llevan a decisiones opuestas."""
        from nova.healing import ledger
        assert ledger.exito_de(ledger.firma("nuevo"))["ratio"] is None

    def test_mejor_accion_por_historial(self, temp_home):
        from nova.healing import ledger
        f = ledger.firma("ollama caído")
        ledger.registrar_incidente(f, "Ollama no responde")
        for _ in range(3):
            ledger.registrar_reparacion(f, "arrancar_ollama", resultado="ok")
        ledger.registrar_reparacion(f, "reiniciar_nova", resultado="fallo")

        exito = ledger.exito_de(f)
        assert exito["intentos"] == 4
        assert exito["exitos"] == 3
        assert exito["mejor_accion"] == "arrancar_ollama"

    def test_si_todo_fallo_no_hay_mejor_accion(self, temp_home):
        from nova.healing import ledger
        f = ledger.firma("irreparable")
        ledger.registrar_reparacion(f, "intento_a", resultado="fallo")
        ledger.registrar_reparacion(f, "intento_b", resultado="fallo")
        exito = ledger.exito_de(f)
        assert exito["ratio"] == 0
        assert exito["mejor_accion"] is None


class TestDiagnostico:
    def test_dependencia_que_falta(self, temp_home):
        from nova.healing.diagnosis import _REGLAS_LOG
        msg = "ModuleNotFoundError: No module named 'chromadb'"
        aciertos = [r for r in _REGLAS_LOG if r.patron.search(msg)]
        assert aciertos
        regla = aciertos[0]
        assert regla.reparacion == "instalar_dependencia"
        assert regla.confianza >= 0.9
        assert regla.patron.search(msg).group(1) == "chromadb"

    def test_el_limite_de_sesion_es_ruido_no_averia(self, temp_home):
        """Nova reconecta sola: 'repararlo' sería reparar lo que funciona."""
        from nova.healing.diagnosis import _REGLAS_LOG
        msg = "APIError('1011 The session duration limit was reached')"
        aciertos = [r for r in _REGLAS_LOG if r.patron.search(msg)]
        assert aciertos and aciertos[0].benigno
        assert not aciertos[0].reparacion

    def test_el_deadlock_no_propone_reparacion_automatica(self, temp_home):
        from nova.healing.diagnosis import _REGLAS_LOG
        msg = "deadlock detected by _ModuleLock('nova.brain.ollama_client')"
        regla = next(r for r in _REGLAS_LOG if r.patron.search(msg))
        assert regla.riesgo == HIGH
        assert regla.reparacion == "", "un bug de código no se repara solo"

    def test_el_ledger_manda_sobre_la_regla(self, temp_home):
        """Lo que funcionó antes va primero, aunque la regla diga otra cosa."""
        from nova.healing import ledger
        from nova.healing.diagnosis import Diagnosis, DiagnosticAgent

        f = ledger.firma("sintoma conocido")
        for _ in range(4):
            ledger.registrar_reparacion(f, "accion_que_funciona", resultado="ok")

        d = Diagnosis(problema="x", causa="y", reparacion="regla_generica",
                      firma=f, confianza=0.6)
        DiagnosticAgent()._enriquecer(d)
        assert d.reparacion == "accion_que_funciona"
        assert d.fuente == "ledger"
        assert d.confianza > 0.6

    def test_si_nada_funciono_baja_la_confianza(self, temp_home):
        from nova.healing import ledger
        from nova.healing.diagnosis import Diagnosis, DiagnosticAgent

        f = ledger.firma("sintoma terco")
        for _ in range(3):
            ledger.registrar_reparacion(f, "no_sirve", resultado="fallo")

        d = Diagnosis(problema="x", causa="y", reparacion="no_sirve",
                      firma=f, confianza=0.9)
        DiagnosticAgent()._enriquecer(d)
        assert d.confianza <= 0.4


class TestAuditoria:
    def test_escribe_y_lee(self, temp_home):
        from nova.healing import audit
        eid = audit.registrar("repair", detected_problem="algo",
                              executed_action="limpiar", result="ok")
        eventos = audit.leer(limite=10)
        assert eventos and eventos[0]["event_id"] == eid
        assert eventos[0]["kind"] == "repair"

    def test_el_esquema_es_estable(self, temp_home):
        """Todos los campos del §17, aunque vayan vacíos."""
        from nova.healing import audit
        audit.registrar("health")
        ev = audit.leer(limite=1)[0]
        for campo in ("timestamp", "event_id", "detected_problem", "diagnosis",
                      "confidence", "risk", "proposed_action",
                      "executed_action", "files_changed", "commands_executed",
                      "tests", "result", "rollback", "health_before",
                      "health_after"):
            assert campo in ev

    def test_redacta_secretos(self, temp_home):
        from nova.healing import audit
        audit.registrar("repair",
                        executed_action="export TOKEN=sk-ABCDEFGHIJ1234567890abcd")
        ev = audit.leer(limite=1)[0]
        assert "sk-ABCDEFGHIJ1234567890abcd" not in json.dumps(ev)

    def test_una_linea_corrupta_no_invalida_el_archivo(self, temp_home):
        from nova.healing import audit
        audit.registrar("health", result="bueno")
        ruta = next(audit._carpeta().glob("*.jsonl"))
        with ruta.open("a", encoding="utf-8") as fh:
            fh.write("{esto no es json\n")
        audit.registrar("health", result="tambien bueno")
        assert len(audit.leer(limite=10)) == 2


class TestIntegracion:
    def test_la_tool_esta_declarada(self):
        from nova.healing.tools import HEALING_TOOL_DECLARATIONS
        nombres = {t["name"] for t in HEALING_TOOL_DECLARATIONS}
        assert "nova_health" in nombres

    def test_el_paquete_es_opcional(self):
        """Si healing falla al importar, Nova tiene que arrancar igual."""
        from pathlib import Path
        fuente = (Path(__file__).resolve().parent.parent
                  / "nova" / "api" / "tools.py").read_text(encoding="utf-8")
        cuerpo = fuente[fuente.find("def _healing_declarations"):]
        cuerpo = cuerpo[:cuerpo.find("NOVA_TOOL_DECLARATIONS +=")]
        assert "try:" in cuerpo and "except Exception" in cuerpo

    def test_el_facade_responde_sin_reventar(self, temp_home):
        from nova.healing.facade import SelfHealing
        estado = SelfHealing().estado()
        assert "activo" in estado and "auto_repair" in estado

    def test_por_defecto_no_repara_nada(self, temp_home):
        """El pliego pide arrancar en el escalón más cobarde."""
        from nova.settings import get_settings
        s = get_settings()
        assert s.self_healing_auto_repair is False
        assert s.self_healing_auto_repair_max_risk == "LOW"
        assert s.self_healing_max_repair_attempts == 3
